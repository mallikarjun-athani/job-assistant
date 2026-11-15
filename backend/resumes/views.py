import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import SuspiciousFileOperation
from django.db import transaction
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ai_assistant.services import (
	AIAnalysisTimedOut,
	AIRateLimited,
	AIServiceNotConfigured,
	CoverLetterGenerationError,
	GroqCoverLetterWriter,
	GroqResumeAnalyzer,
	GroqServiceUnavailable,
	InvalidAIResponse,
	JobDescriptionTooLarge,
	MAX_JOB_DESCRIPTION_CHARS,
	MissingCandidateProfile,
	ResumeAnalysisError,
	ResumeTextTooLarge,
)
from jobs.models import Job

from .forms import CoverLetterForm, ResumeUploadForm
from .models import CoverLetter, Resume, ResumeAnalysis, ResumeScore
from .scoring import is_resume_scoring_configured, score_resume
from .services import (
	DocumentBuildError,
	ResumeExtractionError,
	build_candidate_profile,
	build_cover_letter_docx,
	build_cover_letter_txt,
	extract_resume_text,
	safe_download_filename,
)


logger = logging.getLogger(__name__)


def _score_resume_safely(resume):
	"""Score a freshly uploaded resume without ever breaking the upload flow."""
	try:
		return score_resume(resume)
	except Exception:
		logger.exception('Unexpected error while scoring resume_id=%s.', resume.pk)
		return None


@login_required
def resume_list(request):
	resumes = Resume.objects.filter(user=request.user).select_related('analysis', 'score')
	return render(
		request,
		'resumes/resume_list.html',
		{'resumes': resumes, 'scoring_configured': is_resume_scoring_configured()},
	)


@login_required
def resume_score(request, pk):
	"""ATS Score page — shows a form with optional JD, triggers VeriWorkly scoring on POST."""
	resume = get_object_or_404(Resume, pk=pk, user=request.user)

	if request.method == 'POST':
		job_description = request.POST.get('job_description', '').strip()
		score_row = score_resume(resume, job_description=job_description)
		if score_row.status == ResumeScore.Status.SCORED:
			messages.success(request, f'ATS Score ready: {score_row.score}/100 ({score_row.label}).')
		elif score_row.status == ResumeScore.Status.PENDING:
			messages.info(request, 'Your resume is being scored. Refresh this page in a moment.')
		else:
			messages.warning(request, score_row.error or 'This resume could not be scored right now.')
		return redirect('resumes:resume_score', pk=resume.pk)

	# GET — render the score page (with previous results if any).
	try:
		score_obj = resume.score
	except ResumeScore.DoesNotExist:
		score_obj = None

	return render(request, 'resumes/resume_ats_score.html', {
		'resume': resume,
		'score': score_obj,
		'scoring_configured': is_resume_scoring_configured(),
	})

@login_required
@require_POST
def resume_analyze(request, pk):
	resume = get_object_or_404(Resume, pk=pk, user=request.user)
	if not resume.extracted_text or not resume.extracted_text.strip():
		messages.error(request, 'This resume does not contain enough text to analyze.')
		return redirect('resumes:resume_detail', pk=resume.pk)

	logger.info('Resume analysis started for resume_id=%s user_id=%s.', resume.pk, request.user.pk)
	try:
		analysis_data = GroqResumeAnalyzer().analyze_resume(resume.extracted_text)
	except AIServiceNotConfigured:
		message = 'AI service is not configured. Please contact the administrator.'
	except ResumeTextTooLarge:
		message = 'This resume is too large to analyze in one request.'
	except AIAnalysisTimedOut:
		message = 'AI analysis timed out. Please try again.'
	except AIRateLimited:
		message = 'AI service is temporarily busy. Please try again later.'
	except InvalidAIResponse:
		message = 'AI returned an invalid response. Please try again.'
	except (GroqServiceUnavailable, ResumeAnalysisError):
		message = 'Unable to analyze the resume right now. Please try again.'
	else:
		with transaction.atomic():
			analysis, _ = ResumeAnalysis.objects.update_or_create(
				resume=resume,
				defaults=analysis_data,
			)
		logger.info('Resume analysis completed for resume_id=%s user_id=%s.', resume.pk, request.user.pk)
		messages.success(request, 'Resume analysis is ready.')
		return redirect('resumes:resume_analysis', pk=resume.pk)

	logger.warning('Resume analysis failed for resume_id=%s user_id=%s.', resume.pk, request.user.pk)
	messages.error(request, message)
	return redirect('resumes:resume_detail', pk=resume.pk)


@login_required
def resume_analysis(request, pk):
	analysis = get_object_or_404(
		ResumeAnalysis.objects.select_related('resume').filter(resume__user=request.user),
		resume_id=pk,
	)
	return render(request, 'resumes/resume_analysis.html', {'analysis': analysis, 'resume': analysis.resume})


@login_required
def resume_detail(request, pk):
	resume = get_object_or_404(Resume, pk=pk, user=request.user)
	try:
		file_available = bool(resume.file) and resume.file.storage.exists(resume.file.name)
	except Exception:
		logger.exception('Unable to check stored resume %s.', resume.pk)
		file_available = False
	return render(
		request,
		'resumes/resume_detail.html',
		{'resume': resume, 'file_available': file_available},
	)


@login_required
def resume_download(request, pk):
	resume = get_object_or_404(Resume, pk=pk, user=request.user)
	try:
		file_handle = resume.file.open('rb')
	except FileNotFoundError:
		messages.error(request, 'This resume file is currently unavailable.')
		return redirect('resumes:resume_detail', pk=resume.pk)
	except Exception:
		logger.exception('Unable to open stored resume %s for download.', resume.pk)
		messages.error(request, 'This resume file is currently unavailable.')
		return redirect('resumes:resume_detail', pk=resume.pk)
	return FileResponse(file_handle, as_attachment=True, filename=resume.original_filename)


@login_required
def resume_delete(request, pk):
	resume = get_object_or_404(Resume, pk=pk, user=request.user)
	if request.method == 'POST':
		try:
			resume.file.storage.delete(resume.file.name)
		except Exception:
			logger.exception('Unable to delete stored resume file %s.', resume.pk)
			messages.error(request, 'The resume file could not be deleted. Please try again.')
			return redirect('resumes:resume_detail', pk=resume.pk)
		resume.delete()
		messages.success(request, 'Your resume has been deleted.')
		return redirect('resumes:resume_list')
	return render(request, 'resumes/resume_confirm_delete.html', {'resume': resume})


@login_required
def resume_builder(request):
	"""View that provides two options: Upload Resume or use ATS Builder iframe."""
	form = ResumeUploadForm(request.POST or None, request.FILES or None)
	
	if request.method == 'POST' and form.is_valid():
		uploaded_file = form.cleaned_data['file']
		try:
			extracted_text = extract_resume_text(uploaded_file)
		except ResumeExtractionError as error:
			form.add_error('file', str(error))
		else:
			resume = form.save(commit=False)
			resume.user = request.user
			resume.original_filename = Resume.clean_original_filename(uploaded_file.name)
			resume.file_type = uploaded_file.name.rsplit('.', 1)[-1].upper()
			resume.file_size = uploaded_file.size
			resume.extracted_text = extracted_text
			try:
				resume.save()
				# Automatically score the resume for ATS readiness
				_score_resume_safely(resume)
				# Automatically analyze the resume upon upload
				if resume.extracted_text.strip():
					analysis_data = GroqResumeAnalyzer().analyze_resume(resume.extracted_text)
					with transaction.atomic():
						ResumeAnalysis.objects.update_or_create(
							resume=resume,
							defaults=analysis_data,
						)
					messages.success(request, 'Resume uploaded and automatically analyzed!')
				else:
					messages.warning(request, 'Resume uploaded but no text found to analyze.')
			except Exception as e:
				logger.exception('Unable to store/analyze an uploaded resume for user %s. Error: %s', request.user.pk, e)
				form.add_error(None, 'The resume could not be fully processed. Please try again.')
			else:
				return redirect('resumes:resume_list')

	return render(request, 'resumes/resume_builder.html', {'form': form})


COVER_LETTER_MAX_CHARS = MAX_JOB_DESCRIPTION_CHARS


def _cover_letter_queryset(user):
	return CoverLetter.objects.filter(user=user).select_related('resume', 'job')


def _default_resume(user):
	return Resume.objects.filter(user=user).order_by('-uploaded_at').first()


@login_required
def cover_letter_list(request):
	"""List saved cover letters and accept a pasted job description to generate a new one."""
	prefill = ''
	job_pk = request.GET.get('job')
	linked_job = None
	if job_pk and str(job_pk).isdigit():
		linked_job = Job.objects.filter(pk=job_pk).first()
		if linked_job:
			prefill = build_job_description_from_job(linked_job)

	form = CoverLetterForm(
		request.POST or None,
		user=request.user,
		initial={'job_description': prefill} if prefill and not request.POST else None,
	)

	if request.method == 'POST' and form.is_valid():
		resume = form.cleaned_data['resume'] or _default_resume(request.user)
		job_description = form.cleaned_data['job_description']
		job = _resolve_linked_job(form.cleaned_data.get('job_pk'))

		if resume is None:
			form.add_error(
				'resume',
				'Upload a resume first so the cover letter can be written from your real experience. '
				'You can add one from the "Create Resume" page.',
			)
			return _render_cover_letter_form(request, form)

		candidate_profile = build_candidate_profile(resume)
		if not candidate_profile:
			form.add_error('resume', 'That resume has no analyzed details yet. Re-upload it so it can be analyzed.')
			return _render_cover_letter_form(request, form)

		logger.info('Cover letter generation started for user_id=%s.', request.user.pk)
		try:
			generated = GroqCoverLetterWriter().generate_cover_letter(candidate_profile, job_description)
		except AIServiceNotConfigured:
			form.add_error(None, 'AI service is not configured. Please contact the administrator.')
			return _render_cover_letter_form(request, form)
		except JobDescriptionTooLarge:
			form.add_error('job_description', 'This job description is too long. Paste a shorter version (under 20,000 characters).')
			return _render_cover_letter_form(request, form)
		except MissingCandidateProfile:
			form.add_error('resume', 'That resume has no analyzed details yet. Re-upload it so it can be analyzed.')
			return _render_cover_letter_form(request, form)
		except AIAnalysisTimedOut:
			form.add_error(None, 'AI generation timed out. Please try again.')
			return _render_cover_letter_form(request, form)
		except AIRateLimited:
			form.add_error(None, 'AI service is temporarily busy. Please try again in a few minutes.')
			return _render_cover_letter_form(request, form)
		except InvalidAIResponse:
			form.add_error(None, 'AI returned an invalid response. Please try again.')
			return _render_cover_letter_form(request, form)
		except (GroqServiceUnavailable, CoverLetterGenerationError):
			form.add_error(None, 'Unable to generate the cover letter right now. Please try again.')
			return _render_cover_letter_form(request, form)
		else:
			cover_letter = CoverLetter.objects.create(
				user=request.user,
				resume=resume,
				job=job,
				job_title=generated['job_title'] or (job.title if job else ''),
				company_name=generated['company_name'] or (job.company_name if job else ''),
				job_description=job_description,
				candidate_profile=candidate_profile,
				content=generated['content'],
			)
			logger.info('Cover letter %s created for user_id=%s.', cover_letter.pk, request.user.pk)
			messages.success(request, 'Your cover letter is ready.')
			return redirect('resumes:cover_letter_detail', pk=cover_letter.pk)

	return _render_cover_letter_form(request, form)


def _render_cover_letter_form(request, form):
	return render(
		request,
		'resumes/cover_letter_list.html',
		{
			'form': form,
			'cover_letters': _cover_letter_queryset(request.user),
			'has_resume': Resume.objects.filter(user=request.user).exists(),
		},
	)


def _resolve_linked_job(job_pk):
	if not job_pk:
		return None
	return Job.objects.filter(pk=job_pk).first()


def build_job_description_from_job(job):
	"""Build a job-description block for a stored Job so it can seed the cover letter form."""
	lines = [f'Title: {job.title}']
	if job.company_name:
		lines.append(f'Company: {job.company_name}')
	if job.location:
		lines.append(f'Location: {job.location}')
	if job.employment_type:
		lines.append(f'Employment type: {job.employment_type}')
	if job.experience_level:
		lines.append(f'Experience level: {job.experience_level}')
	if job.description:
		lines.extend(['', job.description])
	return '\n'.join(lines).strip()[:COVER_LETTER_MAX_CHARS]


@login_required
def cover_letter_detail(request, pk):
	cover_letter = get_object_or_404(_cover_letter_queryset(request.user), pk=pk)
	return render(request, 'resumes/cover_letter_detail.html', {'cover_letter': cover_letter})


@login_required
def cover_letter_download(request, pk):
	cover_letter = get_object_or_404(_cover_letter_queryset(request.user), pk=pk)
	format_param = (request.GET.get('format') or 'docx').lower()
	base_name = safe_download_filename([cover_letter.company_name, cover_letter.job_title])

	if format_param == 'txt':
		filename = f'{base_name}-cover-letter.txt'
		content_type = 'text/plain; charset=utf-8'
		payload = build_cover_letter_txt(cover_letter)
	else:
		filename = f'{base_name}-cover-letter.docx'
		content_type = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
		try:
			payload = build_cover_letter_docx(cover_letter)
		except DocumentBuildError:
			logger.exception('Unable to build DOCX for cover letter %s.', cover_letter.pk)
			messages.error(request, 'The document could not be created. Try the TXT download instead.')
			return redirect('resumes:cover_letter_detail', pk=cover_letter.pk)

	response = HttpResponse(payload, content_type=content_type)
	response['Content-Disposition'] = f'attachment; filename="{filename}"'
	return response


@login_required
def cover_letter_delete(request, pk):
	cover_letter = get_object_or_404(_cover_letter_queryset(request.user), pk=pk)
	if request.method == 'POST':
		cover_letter.delete()
		messages.success(request, 'The cover letter has been deleted.')
		return redirect('resumes:cover_letter_list')
	return render(request, 'resumes/cover_letter_confirm_delete.html', {'cover_letter': cover_letter})
