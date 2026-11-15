from io import BytesIO
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf
from docx import Document
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile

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
	MissingCandidateProfile,
	ResumeTextTooLarge,
	build_cover_letter_prompt,
	normalize_cover_letter_body,
	normalize_job_description,
)
from accounts.models import User
from jobs.models import Job

from .models import CoverLetter, Resume, ResumeAnalysis, ResumeScore
from .scoring import (
	VeriWorklyATSScorer,
	ResumeScoringFailed,
	ResumeScoringNotConfigured,
	is_resume_scoring_configured,
	score_resume,
)
from .services import (
	build_candidate_profile,
	build_cover_letter_docx,
	build_cover_letter_txt,
	extract_docx_text,
	extract_pdf_text,
	safe_download_filename,
)
from .views import resume_download


class ResumeFlowTests(TestCase):
	password = 'Strong-Test-Pass-942!'

	def setUp(self):
		media_directory = TemporaryDirectory()
		self.addCleanup(media_directory.cleanup)
		media_settings = override_settings(MEDIA_ROOT=media_directory.name)
		media_settings.enable()
		self.addCleanup(media_settings.disable)
		self.user = self.create_user()
		self.client.force_login(self.user)

	def create_user(self, email='candidate@example.com'):
		return User.objects.create_user(email=email, password=self.password)

	def create_resume(self, filename='candidate.pdf'):
		resume = Resume.objects.create(
			user=self.user,
			file=SimpleUploadedFile(filename, b'%PDF-1.4 test', content_type='application/pdf'),
			original_filename=filename,
			file_type=Resume.FileType.PDF,
			file_size=2048,
			extracted_text='Jordan Candidate\nSkills: Python, Django',
		)
		return resume

	def create_pdf(self, text='Jordan Candidate'):
		document = pymupdf.open()
		page = document.new_page()
		page.insert_text((72, 72), text)
		contents = document.tobytes()
		document.close()
		return SimpleUploadedFile('candidate.pdf', contents, content_type='application/pdf')

	def create_docx(self, paragraphs=None, filename='candidate.docx'):
		document = Document()
		for paragraph in paragraphs or ['Jordan Candidate', 'Skills: Python, Django']:
			document.add_paragraph(paragraph)
		contents = BytesIO()
		document.save(contents)
		return SimpleUploadedFile(
			filename,
			contents.getvalue(),
			content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
		)

	def upload_url(self):
		return reverse('resumes:resume_builder')

	def list_url(self):
		return reverse('resumes:resume_list')

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume')
	def test_authenticated_user_can_upload_pdf(self, analyze_resume):
		analyze_resume.return_value = sample_analysis()

		response = self.client.post(self.upload_url(), {'file': self.create_pdf()})

		self.assertRedirects(response, self.list_url())
		resume = Resume.objects.get(user=self.user)
		self.assertEqual(resume.file_type, Resume.FileType.PDF)
		self.assertIn('Jordan Candidate', resume.extracted_text)
		self.assertTrue(resume.file.storage.exists(resume.file.name))
		self.assertTrue(resume.file.name.startswith(f'resumes/user_{self.user.pk}/'))

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume')
	def test_authenticated_user_can_upload_docx(self, analyze_resume):
		analyze_resume.return_value = sample_analysis()

		response = self.client.post(self.upload_url(), {'file': self.create_docx()})

		self.assertRedirects(response, self.list_url())
		resume = Resume.objects.get(user=self.user)
		self.assertEqual(resume.file_type, Resume.FileType.DOCX)
		self.assertIn('Skills: Python, Django', resume.extracted_text)

	def test_unauthenticated_user_cannot_upload(self):
		self.client.logout()

		response = self.client.post(self.upload_url(), {'file': self.create_pdf()})

		self.assertRedirects(response, f'{reverse("login")}?next={self.upload_url()}')
		self.assertEqual(Resume.objects.count(), 0)

	def test_invalid_file_extension_is_rejected(self):
		upload = SimpleUploadedFile('program.exe', b'MZ executable')

		response = self.client.post(self.upload_url(), {'file': upload})

		self.assertContains(response, 'Only PDF and DOCX resume files are supported.')
		self.assertEqual(Resume.objects.count(), 0)

	def test_file_larger_than_five_mb_is_rejected(self):
		upload = SimpleUploadedFile('large.pdf', b'x' * (5 * 1024 * 1024 + 1))

		response = self.client.post(self.upload_url(), {'file': upload})

		self.assertContains(response, 'File size must be 5 MB or smaller.')
		self.assertEqual(Resume.objects.count(), 0)

	def test_file_contents_must_match_supported_document_type(self):
		upload = SimpleUploadedFile('not-a-pdf.pdf', b'<html>not a PDF</html>')

		response = self.client.post(self.upload_url(), {'file': upload})

		self.assertContains(response, 'The file content is not a valid PDF or DOCX document.')
		self.assertEqual(Resume.objects.count(), 0)

	def test_pdf_text_extraction_reads_all_pages_in_order(self):
		document = pymupdf.open()
		for text in ('First page text', 'Second page text'):
			page = document.new_page()
			page.insert_text((72, 72), text)
		upload = SimpleUploadedFile('multi.pdf', document.tobytes())
		document.close()

		extracted = extract_pdf_text(upload)

		self.assertLess(extracted.index('First page text'), extracted.index('Second page text'))

	def test_docx_text_extraction_preserves_paragraphs(self):
		upload = self.create_docx(['Name', 'Skills:', 'Python', 'Django'])

		extracted = extract_docx_text(upload)

		self.assertEqual(extracted, 'Name\nSkills:\nPython\nDjango')

	def test_corrupted_and_empty_documents_are_rejected_without_records(self):
		for upload in (
			SimpleUploadedFile('corrupt.pdf', b'%PDF-not-a-real-document'),
			self.create_docx(['']),
		):
			with self.subTest(filename=upload.name):
				response = self.client.post(self.upload_url(), {'file': upload})
				self.assertEqual(response.status_code, 200)
		self.assertEqual(Resume.objects.count(), 0)

	def test_resume_list_shows_only_current_users_resumes(self):
		own_resume = self.create_owned_resume()
		other_user = self.create_user('another@example.com')
		other_resume = self.create_owned_resume(user=other_user, filename='private.pdf')

		response = self.client.get(self.list_url())

		self.assertContains(response, own_resume.original_filename)
		self.assertNotContains(response, other_resume.original_filename)

	def test_user_can_view_own_resume_and_extracted_text_is_escaped(self):
		resume = self.create_owned_resume(extracted_text='<script>alert(1)</script>')

		response = self.client.get(reverse('resumes:resume_detail', args=[resume.pk]))

		self.assertEqual(response.status_code, 200)
		self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
		self.assertNotContains(response, '<script>alert(1)</script>')

	def test_user_cannot_view_another_users_resume(self):
		other_resume = self.create_owned_resume(user=self.create_user('another@example.com'))

		response = self.client.get(reverse('resumes:resume_detail', args=[other_resume.pk]))

		self.assertEqual(response.status_code, 404)

	def test_user_can_delete_own_resume_and_stored_file(self):
		resume = self.create_owned_resume()
		stored_name = resume.file.name

		response = self.client.post(reverse('resumes:resume_delete', args=[resume.pk]))

		self.assertRedirects(response, self.list_url())
		self.assertFalse(Resume.objects.filter(pk=resume.pk).exists())
		self.assertFalse(resume.file.storage.exists(stored_name))

	def test_delete_confirmation_does_not_delete_on_get(self):
		resume = self.create_owned_resume()

		response = self.client.get(reverse('resumes:resume_delete', args=[resume.pk]))

		self.assertContains(response, 'Are you sure you want to delete this resume?')
		self.assertTrue(Resume.objects.filter(pk=resume.pk).exists())

	def test_user_cannot_delete_another_users_resume(self):
		other_resume = self.create_owned_resume(user=self.create_user('another@example.com'))

		response = self.client.post(reverse('resumes:resume_delete', args=[other_resume.pk]))

		self.assertEqual(response.status_code, 404)
		self.assertTrue(Resume.objects.filter(pk=other_resume.pk).exists())

	def test_delete_requires_csrf_token(self):
		resume = self.create_owned_resume()
		csrf_client = Client(enforce_csrf_checks=True)
		csrf_client.force_login(self.user)

		response = csrf_client.post(reverse('resumes:resume_delete', args=[resume.pk]))

		self.assertEqual(response.status_code, 403)
		self.assertTrue(Resume.objects.filter(pk=resume.pk).exists())

	def test_user_can_download_own_resume(self):
		resume = self.create_owned_resume()
		request = RequestFactory().get(reverse('resumes:resume_download', args=[resume.pk]))
		request.user = self.user

		response = resume_download(request, resume.pk)

		self.assertEqual(response.status_code, 200)
		self.assertIn('attachment', response['Content-Disposition'])
		self.assertIn(resume.original_filename, response['Content-Disposition'])
		response.file_to_stream.close()

	def test_user_cannot_download_another_users_resume(self):
		other_resume = self.create_owned_resume(user=self.create_user('another@example.com'))

		response = self.client.get(reverse('resumes:resume_download', args=[other_resume.pk]))

		self.assertEqual(response.status_code, 404)

	def test_missing_resume_file_shows_a_friendly_message(self):
		resume = self.create_owned_resume()
		resume.file.storage.delete(resume.file.name)

		response = self.client.get(reverse('resumes:resume_download', args=[resume.pk]), follow=True)

		self.assertRedirects(response, reverse('resumes:resume_detail', args=[resume.pk]))
		self.assertContains(response, 'This resume file is currently unavailable.')

	def test_dashboard_displays_resume_count_and_manage_link(self):
		self.create_owned_resume()

		response = self.client.get(reverse('dashboard'))

		self.assertContains(response, 'Total Resumes: 1')
		self.assertContains(response, reverse('resumes:resume_list'))

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume')
	def test_authenticated_user_can_analyze_own_resume(self, analyze_resume):
		analyze_resume.return_value = sample_analysis()
		resume = self.create_owned_resume()

		response = self.client.post(reverse('resumes:resume_analyze', args=[resume.pk]))

		self.assertRedirects(response, reverse('resumes:resume_analysis', args=[resume.pk]))
		analysis = ResumeAnalysis.objects.get(resume=resume)
		self.assertEqual(analysis.personal_info['name'], 'Test User')
		self.assertEqual(analysis.skills, ['Python', 'Django'])
		analyze_resume.assert_called_once_with(resume.extracted_text)

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume')
	def test_unauthenticated_user_cannot_analyze(self, analyze_resume):
		resume = self.create_owned_resume()
		self.client.logout()

		response = self.client.post(reverse('resumes:resume_analyze', args=[resume.pk]))

		self.assertRedirects(
			response,
			f'{reverse("login")}?next={reverse("resumes:resume_analyze", args=[resume.pk])}',
		)
		analyze_resume.assert_not_called()

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume')
	def test_user_cannot_analyze_another_users_resume(self, analyze_resume):
		other_resume = self.create_owned_resume(user=self.create_user('another@example.com'))

		response = self.client.post(reverse('resumes:resume_analyze', args=[other_resume.pk]))

		self.assertEqual(response.status_code, 404)
		analyze_resume.assert_not_called()

	def test_user_cannot_view_another_users_analysis(self):
		other_resume = self.create_owned_resume(user=self.create_user('another@example.com'))
		ResumeAnalysis.objects.create(resume=other_resume, **sample_analysis())

		response = self.client.get(reverse('resumes:resume_analysis', args=[other_resume.pk]))

		self.assertEqual(response.status_code, 404)

	def test_analysis_page_requires_authentication(self):
		resume = self.create_owned_resume()
		ResumeAnalysis.objects.create(resume=resume, **sample_analysis())
		self.client.logout()

		response = self.client.get(reverse('resumes:resume_analysis', args=[resume.pk]))

		analysis_url = reverse('resumes:resume_analysis', args=[resume.pk])
		self.assertRedirects(response, f'{reverse("login")}?next={analysis_url}')

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume')
	def test_analyze_endpoint_requires_post(self, analyze_resume):
		resume = self.create_owned_resume()

		response = self.client.get(reverse('resumes:resume_analyze', args=[resume.pk]))

		self.assertEqual(response.status_code, 405)
		analyze_resume.assert_not_called()

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume')
	def test_empty_extracted_text_is_rejected(self, analyze_resume):
		resume = self.create_owned_resume(extracted_text='  \n ')

		response = self.client.post(
			reverse('resumes:resume_analyze', args=[resume.pk]),
			follow=True,
		)

		self.assertContains(response, 'This resume does not contain enough text to analyze.')
		self.assertFalse(ResumeAnalysis.objects.filter(resume=resume).exists())
		analyze_resume.assert_not_called()

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume')
	def test_reanalysis_updates_existing_analysis(self, analyze_resume):
		resume = self.create_owned_resume()
		old_analysis = ResumeAnalysis.objects.create(resume=resume, **sample_analysis('First summary'))
		analyze_resume.return_value = sample_analysis('Updated summary')

		response = self.client.post(reverse('resumes:resume_analyze', args=[resume.pk]))

		self.assertRedirects(response, reverse('resumes:resume_analysis', args=[resume.pk]))
		old_analysis.refresh_from_db()
		self.assertEqual(old_analysis.summary, 'Updated summary')
		self.assertEqual(ResumeAnalysis.objects.filter(resume=resume).count(), 1)

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume', side_effect=InvalidAIResponse)
	def test_invalid_ai_response_is_not_saved(self, analyze_resume):
		resume = self.create_owned_resume()

		response = self.client.post(
			reverse('resumes:resume_analyze', args=[resume.pk]),
			follow=True,
		)

		self.assertContains(response, 'AI returned an invalid response. Please try again.')
		self.assertFalse(ResumeAnalysis.objects.filter(resume=resume).exists())

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume', side_effect=GroqServiceUnavailable)
	def test_groq_api_error_is_handled(self, analyze_resume):
		resume = self.create_owned_resume()

		response = self.client.post(
			reverse('resumes:resume_analyze', args=[resume.pk]),
			follow=True,
		)

		self.assertContains(response, 'Unable to analyze the resume right now. Please try again.')
		self.assertFalse(ResumeAnalysis.objects.filter(resume=resume).exists())

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume', side_effect=AIAnalysisTimedOut)
	def test_groq_timeout_is_handled(self, analyze_resume):
		resume = self.create_owned_resume()

		response = self.client.post(
			reverse('resumes:resume_analyze', args=[resume.pk]),
			follow=True,
		)

		self.assertContains(response, 'AI analysis timed out. Please try again.')

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume', side_effect=AIRateLimited)
	def test_groq_rate_limit_is_handled(self, analyze_resume):
		resume = self.create_owned_resume()

		response = self.client.post(
			reverse('resumes:resume_analyze', args=[resume.pk]),
			follow=True,
		)

		self.assertContains(response, 'AI service is temporarily busy. Please try again later.')

	@patch('ai_assistant.services.Groq')
	def test_missing_groq_configuration_is_handled_without_api_call(self, groq_client):
		resume = self.create_owned_resume()
		with override_settings(GROQ_API_KEY=''):
			response = self.client.post(
				reverse('resumes:resume_analyze', args=[resume.pk]),
				follow=True,
			)

		self.assertContains(response, 'AI service is not configured. Please contact the administrator.')
		groq_client.assert_not_called()

	@patch('ai_assistant.services.Groq')
	def test_groq_invalid_json_is_rejected(self, groq_client):
		groq_client.return_value.chat.completions.create.return_value = SimpleNamespace(
			choices=[SimpleNamespace(message=SimpleNamespace(content='not-json'))],
		)
		with override_settings(GROQ_API_KEY='test-key', GROQ_MODEL='test-model'):
			with self.assertRaises(InvalidAIResponse):
				GroqResumeAnalyzer().analyze_resume('A resume with enough text.')

	@patch('ai_assistant.services.Groq')
	def test_groq_response_with_invalid_schema_is_rejected(self, groq_client):
		invalid_data = sample_analysis()
		invalid_data['skills'] = 'Python'
		groq_client.return_value.chat.completions.create.return_value = SimpleNamespace(
			choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(invalid_data)))],
		)
		with override_settings(GROQ_API_KEY='test-key', GROQ_MODEL='test-model'):
			with self.assertRaises(InvalidAIResponse):
				GroqResumeAnalyzer().analyze_resume('A resume with enough text.')

	def test_resume_input_size_limit_rejects_without_truncation(self):
		with patch('ai_assistant.services.MAX_RESUME_ANALYSIS_CHARS', 5):
			with self.assertRaises(ResumeTextTooLarge):
				GroqResumeAnalyzer().analyze_resume('This input is too long.')

	@patch('ai_assistant.services.Groq')
	def test_groq_request_uses_configured_model_and_strict_schema(self, groq_client):
		groq_client.return_value.chat.completions.create.return_value = SimpleNamespace(
			choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(sample_analysis())))],
		)
		with override_settings(GROQ_API_KEY='test-key', GROQ_MODEL='configured-model'):
			result = GroqResumeAnalyzer().analyze_resume('  Jordan   Candidate\n\n\nPython  ')

		request = groq_client.return_value.chat.completions.create.call_args.kwargs
		self.assertEqual(request['model'], 'configured-model')
		self.assertEqual(request['response_format']['type'], 'json_schema')
		self.assertTrue(request['response_format']['json_schema']['strict'])
		self.assertEqual(request['messages'][1]['content'], 'Jordan Candidate\n\nPython')
		self.assertEqual(result['personal_info']['name'], 'Test User')

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume', side_effect=ResumeTextTooLarge)
	def test_oversized_resume_is_not_silently_truncated(self, analyze_resume):
		resume = self.create_owned_resume()

		response = self.client.post(
			reverse('resumes:resume_analyze', args=[resume.pk]),
			follow=True,
		)

		self.assertContains(response, 'This resume is too large to analyze in one request.')
		self.assertFalse(ResumeAnalysis.objects.filter(resume=resume).exists())

	def test_analysis_page_displays_structured_sections_not_raw_json(self):
		resume = self.create_owned_resume()
		ResumeAnalysis.objects.create(resume=resume, **sample_analysis())

		response = self.client.get(reverse('resumes:resume_analysis', args=[resume.pk]))

		self.assertContains(response, 'Personal Information')
		self.assertContains(response, 'Professional Summary')
		self.assertContains(response, 'Test User')
		self.assertContains(response, 'Python')
		self.assertNotContains(response, 'personal_info":')

	def test_resume_list_and_dashboard_show_analysis_status_and_counts(self):
		analyzed_resume = self.create_owned_resume(filename='analyzed.pdf')
		ResumeAnalysis.objects.create(resume=analyzed_resume, **sample_analysis())
		pending_resume = self.create_owned_resume(filename='pending.pdf')

		list_response = self.client.get(self.list_url())
		dashboard_response = self.client.get(reverse('dashboard'))

		self.assertContains(list_response, 'Analysis available')
		self.assertContains(list_response, 'Not analyzed')
		self.assertNotContains(list_response, 'View Analysis')
		self.assertNotContains(list_response, 'Re-analyze Resume')
		self.assertNotContains(list_response, 'Analyze Resume')
		self.assertContains(dashboard_response, 'Total Resumes: 2')
		self.assertContains(dashboard_response, 'Analyzed Resumes: 1')
		self.assertEqual(ResumeAnalysis.objects.filter(resume=pending_resume).count(), 0)

	def create_owned_resume(self, user=None, filename='candidate.pdf', extracted_text='Resume text'):
		user = user or self.user
		return Resume.objects.create(
			user=user,
			file=SimpleUploadedFile(filename, b'%PDF-1.7 test file'),
			original_filename=filename,
			file_type='PDF',
			file_size=20,
			extracted_text=extracted_text,
		)


def sample_scoring_response():
	return {
		'score': 84,
		'job_match_score': 90,
		'sections': [
			{'key': 'skills', 'label': 'Skills', 'score': 85, 'passed': 3, 'total': 3, 'lost': 0},
			{'key': 'format', 'label': 'Format', 'score': 80, 'passed': 2, 'total': 2, 'lost': 0},
		],
		'strengths': ['Python listed', 'Clear headings'],
		'failed_checks': [
			{'category': 'format', 'evidence': 'Too short', 'fix': 'Add more experience', 'score_impact': 10}
		],
		'prioritized_fixes': ['Add more experience'],
		'matched_keywords': ['Python', 'Django'],
		'missing_keywords': ['PostgreSQL'],
		'checks_passed': 25,
		'checks_total': 26,
		'word_count': 150,
		'raw': {'score': 84},
	}


class ResumeScoringServiceTests(TestCase):
	def setUp(self):
		self.user = User.objects.create_user(email='scorer@example.com', password='Strong-Test-Pass-942!')
		self.media_directory = TemporaryDirectory()
		self.addCleanup(self.media_directory.cleanup)
		media_settings = override_settings(MEDIA_ROOT=self.media_directory.name)
		media_settings.enable()
		self.addCleanup(media_settings.disable)

	def create_resume(self, filename='candidate.pdf'):
		return Resume.objects.create(
			user=self.user,
			file=SimpleUploadedFile(filename, b'%PDF-1.7 test file'),
			original_filename=filename,
			file_type=Resume.FileType.PDF,
			file_size=20,
			extracted_text='Jordan Candidate\nSkills: Python, Django',
		)

	def test_scorer_runs_local_engine(self):
		result = VeriWorklyATSScorer().score('Jordan Candidate\njordan@example.com\nExperience\nSoftware Engineer')
		self.assertIn('score', result)
		self.assertIsInstance(result['score'], int)
		self.assertIn('sections', result)

	def test_score_resume_persists_successful_result(self):
		resume = self.create_resume()

		with patch('resumes.scoring.VeriWorklyATSScorer.score', return_value=sample_scoring_response()):
			score_row = score_resume(resume)

		self.assertEqual(score_row.status, ResumeScore.Status.SCORED)
		self.assertEqual(score_row.score, 84)
		self.assertEqual(score_row.label, 'Strong')
		self.assertIsNotNone(score_row.scored_at)
		self.assertTrue(Resume.objects.get(pk=resume.pk).score.is_available)

	def test_score_resume_marks_unavailable_when_no_text(self):
		resume = self.create_resume()
		resume.extracted_text = ''
		resume.save()
		score_row = score_resume(resume)
		self.assertEqual(score_row.status, ResumeScore.Status.UNAVAILABLE)
		self.assertIn('contains no text', score_row.error)
		self.assertIsNone(score_row.score)

	def test_score_resume_marks_unavailable_without_configuration(self):
		resume = self.create_resume()
		with patch('resumes.scoring.is_resume_scoring_configured', return_value=False):
			score_row = score_resume(resume)
		self.assertEqual(score_row.status, ResumeScore.Status.UNAVAILABLE)
		self.assertIn('ATS scoring is not set up', score_row.error)
		self.assertIsNone(score_row.score)

	def test_score_resume_records_provider_failure_without_raising(self):
		resume = self.create_resume()
		with patch('resumes.scoring.VeriWorklyATSScorer.score', side_effect=ResumeScoringFailed('boom')):
			score_row = score_resume(resume)
		self.assertEqual(score_row.status, ResumeScore.Status.FAILED)
		self.assertEqual(score_row.error, 'boom')
		self.assertIsNone(score_row.score)

	def test_score_resume_replaces_previous_score_on_rescore(self):
		resume = self.create_resume()
		ResumeScore.objects.create(resume=resume, status=ResumeScore.Status.SCORED, score=40)
		with patch(
			'resumes.scoring.VeriWorklyATSScorer.score',
			return_value=sample_scoring_response() | {'score': 88},
		):
			score_row = score_resume(resume)
		self.assertEqual(ResumeScore.objects.filter(resume=resume).count(), 1)
		self.assertEqual(score_row.score, 88)
		self.assertEqual(score_row.label, 'Excellent')


class ResumeScoreFlowTests(TestCase):
	password = 'Strong-Test-Pass-942!'

	def setUp(self):
		self.user = User.objects.create_user(email='scoreflow@example.com', password=self.password)
		self.client.force_login(self.user)
		self.other_user = User.objects.create_user(email='other@example.com', password=self.password)

	def create_resume(self, user=None, filename='candidate.pdf'):
		return Resume.objects.create(
			user=user or self.user,
			file=SimpleUploadedFile(filename, b'%PDF-1.7 test file'),
			original_filename=filename,
			file_type=Resume.FileType.PDF,
			file_size=20,
			extracted_text='Jordan Candidate',
		)

	def test_list_shows_score_for_every_uploaded_resume(self):
		first = self.create_resume(filename='first.pdf')
		second = self.create_resume(filename='second.pdf')
		ResumeScore.objects.create(resume=first, status=ResumeScore.Status.SCORED, score=61)
		ResumeScore.objects.create(resume=second, status=ResumeScore.Status.SCORED, score=93)

		response = self.client.get(reverse('resumes:resume_list'))

		self.assertContains(response, 'ATS Score 61/100')
		self.assertContains(response, 'ATS Score 93/100')

	@patch('resumes.views.GroqResumeAnalyzer.analyze_resume')
	def test_upload_scores_resume_automatically(self, analyze_resume):
		analyze_resume.return_value = sample_analysis()

		with patch(
			'resumes.scoring.VeriWorklyATSScorer.score',
			return_value=sample_scoring_response() | {'score': 77},
		):
			response = self.client.post(reverse('resumes:resume_builder'), {'file': self._pdf_upload()})

		resume = Resume.objects.get(user=self.user)
		self.assertRedirects(response, reverse('resumes:resume_list'))
		self.assertEqual(resume.score.score, 77)
		self.assertEqual(resume.score.status, ResumeScore.Status.SCORED)

	def _pdf_upload(self):
		document = pymupdf.open()
		page = document.new_page()
		page.insert_text((72, 72), 'Jordan Candidate')
		contents = document.tobytes()
		document.close()
		return SimpleUploadedFile('candidate.pdf', contents, content_type='application/pdf')

	@patch('resumes.views.score_resume')
	def test_manual_score_action_runs_and_reports_result(self, score_mock):
		resume = self.create_resume()
		score_mock.return_value = ResumeScore(
			status=ResumeScore.Status.SCORED,
			score=88,
		)

		response = self.client.post(reverse('resumes:resume_score', args=[resume.pk]), {'job_description': 'Python dev'})

		score_mock.assert_called_once_with(resume, job_description='Python dev')
		self.assertRedirects(response, reverse('resumes:resume_score', args=[resume.pk]))

	@patch('resumes.views.score_resume')
	def test_manual_score_action_reports_the_new_score_in_a_flash(self, score_mock):
		resume = self.create_resume()
		score_mock.return_value = ResumeScore(status=ResumeScore.Status.SCORED, score=88)

		response = self.client.post(reverse('resumes:resume_score', args=[resume.pk]), follow=True)

		self.assertEqual(response.redirect_chain[-1][0], reverse('resumes:resume_score', args=[resume.pk]))
		self.assertContains(response, 'ATS Score ready: 88/100 (Excellent).')

	@patch('resumes.views.score_resume')
	def test_manual_score_action_surfaces_failure_reason(self, score_mock):
		resume = self.create_resume()
		score_mock.return_value = ResumeScore(
			status=ResumeScore.Status.UNAVAILABLE,
			error='ATS scoring is not set up yet.',
		)

		response = self.client.post(reverse('resumes:resume_score', args=[resume.pk]), follow=True)

		self.assertContains(response, 'ATS scoring is not set up yet.')

	def test_manual_score_renders_get_page(self):
		resume = self.create_resume()
		response = self.client.get(reverse('resumes:resume_score', args=[resume.pk]))
		self.assertEqual(response.status_code, 200)
		self.assertContains(response, 'ATS Score Checker')

	def test_manual_score_cannot_target_another_users_resume(self):
		other_resume = self.create_resume(user=self.other_user)

		response = self.client.post(reverse('resumes:resume_score', args=[other_resume.pk]))

		self.assertEqual(response.status_code, 404)
		self.assertFalse(ResumeScore.objects.filter(resume=other_resume).exists())

	def test_manual_score_requires_login(self):
		resume = self.create_resume()
		self.client.logout()

		response = self.client.post(reverse('resumes:resume_score', args=[resume.pk]))

		self.assertRedirects(response, f'{reverse("login")}?next={reverse("resumes:resume_score", args=[resume.pk])}')

	def test_resume_detail_shows_score_report(self):
		resume = self.create_resume()
		ResumeScore.objects.create(
			resume=resume,
			status=ResumeScore.Status.SCORED,
			score=91,
			suggested_summary='Rewrite your summary.',
			sections=[
				{
					'key': 'skills',
					'label': 'Skills',
					'pros': ['Python listed'],
					'cons': [{'message': 'Missing metrics', 'tips': ['Quantify results']}],
				}
			],
		)

		response = self.client.get(reverse('resumes:resume_detail', args=[resume.pk]))

		self.assertContains(response, 'ATS Score Report')
		self.assertContains(response, 'Excellent')
		self.assertContains(response, 'Python listed')
		self.assertContains(response, 'Missing metrics')
		self.assertContains(response, 'Quantify results')
		self.assertContains(response, 'Rewrite your summary.')

	def test_resume_detail_shows_scoring_unavailable_reason(self):
		resume = self.create_resume()
		ResumeScore.objects.create(
			resume=resume,
			status=ResumeScore.Status.UNAVAILABLE,
			error='Resume scoring is not configured yet.',
		)

		response = self.client.get(reverse('resumes:resume_detail', args=[resume.pk]))

		self.assertContains(response, 'Scoring unavailable')
		self.assertContains(response, 'Resume scoring is not configured yet.')

	def test_resume_detail_hides_score_action_when_already_scored(self):
		resume = self.create_resume()
		ResumeScore.objects.create(resume=resume, status=ResumeScore.Status.SCORED, score=75)

		response = self.client.get(reverse('resumes:resume_detail', args=[resume.pk]))

		self.assertNotContains(response, 'Score this resume')

	def test_resume_list_warns_when_scoring_is_not_configured(self):
		self.create_resume()
		with patch('resumes.views.is_resume_scoring_configured', return_value=False):
			response = self.client.get(reverse('resumes:resume_list'))
		self.assertContains(response, 'Automatic ATS scoring is off.')


SAMPLE_JOB_DESCRIPTION = (  # noqa: E305
	'We are hiring a Django backend engineer to build REST APIs with Python and PostgreSQL. '
	'You will design scalable services, review code, and work closely with product teams. '
	'Experience with Docker and cloud deployments is a plus.'
)


def sample_cover_letter_result(job_title='Backend Engineer', company='Acme Corp'):
	return {
		'job_title': job_title,
		'company_name': company,
		'content': (
			'Dear Hiring Manager,\n\n'
			'I am excited to apply for the Backend Engineer role at Acme Corp. '
			'My Python and Django experience aligns closely with your requirements.\n\n'
			'Sincerely,\nTest User'
		),
	}


class CoverLetterFlowTests(TestCase):
	password = 'Strong-Test-Pass-942!'

	def setUp(self):
		self.user = User.objects.create_user(email='writer@example.com', password=self.password)
		self.client.force_login(self.user)

	def create_user(self, email='writer@example.com'):
		return User.objects.create_user(email=email, password=self.password)

	def create_resume(self, user=None, analyzed=True, filename='candidate.pdf'):
		user = user or self.user
		resume = Resume.objects.create(
			user=user,
			file=SimpleUploadedFile(filename, b'%PDF-1.7 test file'),
			original_filename=filename,
			file_type='PDF',
			file_size=20,
			extracted_text='Jordan Candidate\nPython, Django',
		)
		if analyzed:
			ResumeAnalysis.objects.create(resume=resume, **sample_analysis())
		return resume

	def create_cover_letter(self, user=None, resume=None, **overrides):
		defaults = {
			'user': user or self.user,
			'resume': resume,
			'job_title': 'Backend Engineer',
			'company_name': 'Acme Corp',
			'job_description': SAMPLE_JOB_DESCRIPTION,
			'candidate_profile': 'Name: Test User\nSkills: Python, Django',
			'content': 'Dear Hiring Manager,\n\nI am excited to apply.\n\nSincerely, Test User',
		}
		defaults.update(overrides)
		return CoverLetter.objects.create(**defaults)

	def generate_url(self):
		return reverse('resumes:cover_letter_list')

	# ── Authentication / access ──
	def test_cover_letter_page_requires_authentication(self):
		self.client.logout()

		response = self.client.get(self.generate_url())

		self.assertRedirects(response, f'{reverse("login")}?next={self.generate_url()}')

	# ── Resume prerequisite ──
	def test_page_warns_when_no_resume_exists(self):
		response = self.client.get(self.generate_url())

		self.assertEqual(response.status_code, 200)
		self.assertContains(response, 'You need a resume before AI can write an accurate cover letter.')
		self.assertFalse(response.context['has_resume'])

	def test_generation_without_resume_is_rejected(self):
		response = self.client.post(self.generate_url(), {'job_description': SAMPLE_JOB_DESCRIPTION})

		self.assertEqual(response.status_code, 200)
		self.assertContains(response, 'Upload a resume first')
		self.assertEqual(CoverLetter.objects.count(), 0)

	def test_generation_with_unanalyzed_resume_is_rejected(self):
		self.create_resume(analyzed=False)

		with patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter') as generate:
			response = self.client.post(self.generate_url(), {'job_description': SAMPLE_JOB_DESCRIPTION})

		self.assertContains(response, 'That resume has no analyzed details yet.')
		generate.assert_not_called()
		self.assertEqual(CoverLetter.objects.count(), 0)

	# ── Validation ──
	def test_short_job_description_is_rejected(self):
		self.create_resume()

		with patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter') as generate:
			response = self.client.post(self.generate_url(), {'job_description': 'Too short'})

		self.assertContains(response, 'Paste a more complete job description')
		generate.assert_not_called()
		self.assertEqual(CoverLetter.objects.count(), 0)

	# ── Successful generation ──
	@patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter')
	def test_generation_creates_cover_letter_and_redirects(self, generate):
		resume = self.create_resume()
		generate.return_value = sample_cover_letter_result()

		response = self.client.post(
			self.generate_url(),
			{'job_description': SAMPLE_JOB_DESCRIPTION, 'resume': str(resume.pk)},
		)

		cover_letter = CoverLetter.objects.get(user=self.user)
		self.assertRedirects(response, reverse('resumes:cover_letter_detail', args=[cover_letter.pk]))
		self.assertEqual(cover_letter.job_title, 'Backend Engineer')
		self.assertEqual(cover_letter.company_name, 'Acme Corp')
		self.assertEqual(cover_letter.resume, resume)
		self.assertEqual(cover_letter.job_description, SAMPLE_JOB_DESCRIPTION)
		self.assertIn('Python', cover_letter.candidate_profile)
		# Candidate profile passed to the AI is derived from the resume, not the raw resume.
		args, _ = generate.call_args
		self.assertIn('Test User', args[0])
		self.assertIn('Django', args[0])
		self.assertIn('Django backend engineer', args[1])

	@patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter')
	def test_generation_defaults_to_most_recent_resume(self, generate):
		self.create_resume(filename='older.pdf')
		newest = self.create_resume(filename='newest.pdf')
		generate.return_value = sample_cover_letter_result()

		self.client.post(self.generate_url(), {'job_description': SAMPLE_JOB_DESCRIPTION})

		cover_letter = CoverLetter.objects.get(user=self.user)
		self.assertEqual(cover_letter.resume, newest)

	@patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter')
	def test_generation_for_prefilled_job_links_job(self, generate):
		self.create_resume()
		job = Job.objects.create(
			provider='test',
			external_id='job-1',
			title='Django Developer',
			company_name='Globex',
			description='Build Django services with Python.',
			job_url='https://example.com/job-1',
		)
		generate.return_value = sample_cover_letter_result()

		response = self.client.post(
			self.generate_url(),
			{'job_description': SAMPLE_JOB_DESCRIPTION, 'job_pk': job.pk},
		)

		cover_letter = CoverLetter.objects.get(user=self.user)
		self.assertRedirects(response, reverse('resumes:cover_letter_detail', args=[cover_letter.pk]))
		self.assertEqual(cover_letter.job, job)

	def test_job_query_parameter_prefills_description(self):
		self.create_resume()
		job = Job.objects.create(
			provider='test',
			external_id='job-2',
			title='Django Developer',
			company_name='Globex',
			description='Build Django services with Python.',
			job_url='https://example.com/job-2',
		)

		response = self.client.get(f'{self.generate_url()}?job={job.pk}')

		self.assertContains(response, 'Django Developer')
		self.assertContains(response, 'Build Django services with Python.')

	@patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter')
	def test_linked_job_supplies_title_and_company_when_ai_returns_blank(self, generate):
		self.create_resume()
		job = Job.objects.create(
			provider='test',
			external_id='job-3',
			title='Django Developer',
			company_name='Globex',
			description='A detailed stored job description about Django and Python work.',
			job_url='https://example.com/job-3',
		)
		generate.return_value = sample_cover_letter_result(job_title='', company='')

		self.client.post(self.generate_url(), {'job_description': SAMPLE_JOB_DESCRIPTION, 'job_pk': job.pk})

		cover_letter = CoverLetter.objects.get(user=self.user)
		self.assertEqual(cover_letter.job_title, 'Django Developer')
		self.assertEqual(cover_letter.company_name, 'Globex')
		self.assertEqual(cover_letter.job, job)

	# ── AI error handling ──
	@patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter', side_effect=AIRateLimited)
	def test_rate_limit_is_handled(self, generate):
		self.create_resume()

		response = self.client.post(self.generate_url(), {'job_description': SAMPLE_JOB_DESCRIPTION})

		self.assertContains(response, 'AI service is temporarily busy. Please try again in a few minutes.')
		self.assertEqual(CoverLetter.objects.count(), 0)

	@patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter', side_effect=AIServiceNotConfigured)
	def test_missing_configuration_is_handled(self, generate):
		self.create_resume()

		response = self.client.post(self.generate_url(), {'job_description': SAMPLE_JOB_DESCRIPTION})

		self.assertContains(response, 'AI service is not configured.')
		self.assertEqual(CoverLetter.objects.count(), 0)

	@patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter', side_effect=InvalidAIResponse)
	def test_invalid_ai_response_is_handled(self, generate):
		self.create_resume()

		response = self.client.post(self.generate_url(), {'job_description': SAMPLE_JOB_DESCRIPTION})

		self.assertContains(response, 'AI returned an invalid response. Please try again.')
		self.assertEqual(CoverLetter.objects.count(), 0)

	@patch('resumes.views.GroqCoverLetterWriter.generate_cover_letter', side_effect=JobDescriptionTooLarge)
	def test_oversized_job_description_is_handled(self, generate):
		self.create_resume()

		response = self.client.post(self.generate_url(), {'job_description': SAMPLE_JOB_DESCRIPTION})

		self.assertContains(response, 'This job description is too long.')

	# ── Listing / isolation ──
	def test_list_shows_only_current_users_letters(self):
		own = self.create_cover_letter(job_title='My Role')
		other = self.create_cover_letter(user=self.create_user('other@example.com'), job_title='Private Role')

		response = self.client.get(self.generate_url())

		self.assertContains(response, own.job_title)
		self.assertNotContains(response, other.job_title)

	def test_user_can_view_own_cover_letter(self):
		letter = self.create_cover_letter(content='A very unique letter body.')

		response = self.client.get(reverse('resumes:cover_letter_detail', args=[letter.pk]))

		self.assertEqual(response.status_code, 200)
		self.assertContains(response, 'A very unique letter body.')

	def test_user_cannot_view_another_users_cover_letter(self):
		other = self.create_cover_letter(user=self.create_user('other@example.com'))

		response = self.client.get(reverse('resumes:cover_letter_detail', args=[other.pk]))

		self.assertEqual(response.status_code, 404)

	# ── Delete ──
	def test_delete_confirmation_does_not_delete_on_get(self):
		letter = self.create_cover_letter()

		response = self.client.get(reverse('resumes:cover_letter_delete', args=[letter.pk]))

		self.assertEqual(response.status_code, 200)
		self.assertContains(response, 'Delete this cover letter?')
		self.assertTrue(CoverLetter.objects.filter(pk=letter.pk).exists())

	def test_user_can_delete_own_cover_letter(self):
		letter = self.create_cover_letter()

		response = self.client.post(reverse('resumes:cover_letter_delete', args=[letter.pk]))

		self.assertRedirects(response, self.generate_url())
		self.assertFalse(CoverLetter.objects.filter(pk=letter.pk).exists())

	def test_user_cannot_delete_another_users_cover_letter(self):
		other = self.create_cover_letter(user=self.create_user('other@example.com'))

		response = self.client.post(reverse('resumes:cover_letter_delete', args=[other.pk]))

		self.assertEqual(response.status_code, 404)
		self.assertTrue(CoverLetter.objects.filter(pk=other.pk).exists())

	def test_delete_requires_csrf_token(self):
		letter = self.create_cover_letter()
		csrf_client = Client(enforce_csrf_checks=True)
		csrf_client.force_login(self.user)

		response = csrf_client.post(reverse('resumes:cover_letter_delete', args=[letter.pk]))

		self.assertEqual(response.status_code, 403)
		self.assertTrue(CoverLetter.objects.filter(pk=letter.pk).exists())

	# ── Download ──
	def test_download_docx_returns_valid_document(self):
		letter = self.create_cover_letter(content='Dear Hiring Manager,\n\nThe docx body.\n\nSincerely.')

		response = self.client.get(reverse('resumes:cover_letter_download', args=[letter.pk]))

		self.assertEqual(response.status_code, 200)
		self.assertIn('attachment', response['Content-Disposition'])
		self.assertIn('.docx', response['Content-Disposition'])
		self.assertEqual(
			response['Content-Type'],
			'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
		)
		document = Document(BytesIO(response.content))
		text = '\n'.join(paragraph.text for paragraph in document.paragraphs)
		self.assertIn('The docx body.', text)
		self.assertIn('Backend Engineer', text)

	def test_download_txt_returns_plain_text(self):
		letter = self.create_cover_letter(content='Plain text letter body.')

		response = self.client.get(
			reverse('resumes:cover_letter_download', args=[letter.pk]),
			{'format': 'txt'},
		)

		self.assertEqual(response.status_code, 200)
		self.assertTrue(response['Content-Type'].startswith('text/plain'))
		self.assertIn('.txt', response['Content-Disposition'])
		self.assertIn('Plain text letter body.', response.content.decode('utf-8'))

	def test_user_cannot_download_another_users_cover_letter(self):
		other = self.create_cover_letter(user=self.create_user('other@example.com'))

		response = self.client.get(reverse('resumes:cover_letter_download', args=[other.pk]))

		self.assertEqual(response.status_code, 404)

	# ── Service-level ──
	def test_normalize_job_description_collapses_whitespace(self):
		normalized = normalize_job_description('  Python   developer\n\n\n\nDjango  ')

		self.assertEqual(normalized, 'Python developer\n\nDjango')

	def test_normalize_job_description_rejects_oversized_input(self):
		with patch('ai_assistant.services.MAX_JOB_DESCRIPTION_CHARS', 5):
			with self.assertRaises(JobDescriptionTooLarge):
				normalize_job_description('This is far too long.')

	def test_build_cover_letter_prompt_requires_candidate_profile(self):
		with self.assertRaises(MissingCandidateProfile):
			build_cover_letter_prompt('   ', SAMPLE_JOB_DESCRIPTION)

	def test_normalize_cover_letter_body_strips_markdown(self):
		body = normalize_cover_letter_body('```\n# Dear Hiring Manager\n\nFirst paragraph.\n\nSecond paragraph.\n```')

		self.assertEqual(body, 'Dear Hiring Manager\n\nFirst paragraph.\n\nSecond paragraph.')

	def test_build_candidate_profile_uses_analysis_facts(self):
		resume = self.create_resume()

		profile = build_candidate_profile(resume)

		self.assertIn('Name: Test User', profile)
		self.assertIn('Skills: Python, Django', profile)
		self.assertIn('Summary: Python developer', profile)

	def test_build_candidate_profile_is_empty_without_analysis(self):
		resume = self.create_resume(analyzed=False)

		self.assertEqual(build_candidate_profile(resume), '')

	def test_safe_download_filename_sanitizes_input(self):
		name = safe_download_filename(['Acme / Corp', '../../etc/passwd'])

		self.assertNotIn('/', name)
		self.assertNotIn('..', name)
		self.assertTrue(name)

	@patch('ai_assistant.services.Groq')
	def test_writer_requests_strict_schema_and_returns_content(self, groq_client):
		groq_client.return_value.chat.completions.create.return_value = SimpleNamespace(
			choices=[SimpleNamespace(
				message=SimpleNamespace(content=json.dumps(sample_cover_letter_result())),
			)],
		)
		with override_settings(GROQ_API_KEY='test-key', GROQ_MODEL='configured-model'):
			result = GroqCoverLetterWriter().generate_cover_letter('Name: Test User', SAMPLE_JOB_DESCRIPTION)

		request = groq_client.return_value.chat.completions.create.call_args.kwargs
		self.assertEqual(request['model'], 'configured-model')
		self.assertEqual(request['response_format']['type'], 'json_schema')
		self.assertTrue(request['response_format']['json_schema']['strict'])
		self.assertIn('CANDIDATE PROFILE', request['messages'][1]['content'])
		self.assertIn(SAMPLE_JOB_DESCRIPTION, request['messages'][1]['content'])
		self.assertEqual(result['job_title'], 'Backend Engineer')
		self.assertEqual(result['company_name'], 'Acme Corp')

	@patch('ai_assistant.services.Groq')
	def test_writer_rejects_invalid_json(self, groq_client):
		groq_client.return_value.chat.completions.create.return_value = SimpleNamespace(
			choices=[SimpleNamespace(message=SimpleNamespace(content='not-json'))],
		)
		with override_settings(GROQ_API_KEY='test-key', GROQ_MODEL='test-model'):
			with self.assertRaises(InvalidAIResponse):
				GroqCoverLetterWriter().generate_cover_letter('Name: Test User', SAMPLE_JOB_DESCRIPTION)

	@patch('ai_assistant.services.Groq')
	def test_writer_rejects_empty_letter_content(self, groq_client):
		groq_client.return_value.chat.completions.create.return_value = SimpleNamespace(
			choices=[SimpleNamespace(
				message=SimpleNamespace(content=json.dumps({'job_title': 'X', 'company_name': 'Y', 'content': '   '})),
			)],
		)
		with override_settings(GROQ_API_KEY='test-key', GROQ_MODEL='test-model'):
			with self.assertRaises(InvalidAIResponse):
				GroqCoverLetterWriter().generate_cover_letter('Name: Test User', SAMPLE_JOB_DESCRIPTION)

	def test_build_cover_letter_docx_and_txt_helpers(self):
		letter = self.create_cover_letter(content='First paragraph.\n\nSecond paragraph.')

		docx_bytes = build_cover_letter_docx(letter)
		txt_bytes = build_cover_letter_txt(letter)

		self.assertGreater(len(docx_bytes), 0)
		self.assertIn(b'Second paragraph.', txt_bytes)
		self.assertIn(b'Backend Engineer', txt_bytes)


def sample_analysis(summary='Python developer'):
	return {
		'personal_info': {
			'name': 'Test User',
			'email': 'test@example.com',
			'phone': None,
			'location': None,
			'linkedin': None,
			'github': None,
			'portfolio': None,
		},
		'summary': summary,
		'skills': ['Python', 'Django'],
		'education': [],
		'experience': [],
		'projects': [],
		'certifications': [],
		'languages': ['English'],
		'keywords': ['Python', 'Django'],
	}

# Create your tests here.
