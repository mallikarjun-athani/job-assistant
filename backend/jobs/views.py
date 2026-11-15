import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_POST

from applications.models import JobApplication

from .models import Job
from .providers import AdzunaJobProvider, ArbeitnowJobProvider, RemotiveJobProvider
from .services import (
    JobDiscoveryError,
    calculate_match_score,
    discover_jobs_for_user,
    get_latest_analyzed_resume_for_user,
    generate_search_queries,
)

logger = logging.getLogger(__name__)

def _search_providers_concurrently(query, location):
    providers = [AdzunaJobProvider(), ArbeitnowJobProvider(), RemotiveJobProvider()]
    jobs = []
    has_errors = False
    with ThreadPoolExecutor(max_workers=3) as executor:
        future_to_provider = {executor.submit(p.search_jobs, query, location=location, page=1): p for p in providers}
        for future in as_completed(future_to_provider):
            try:
                res = future.result()
                if res:
                    jobs.extend(res)
            except Exception as exc:
                p_name = future_to_provider[future].__class__.__name__
                logger.exception('%s failed for query "%s": %s', p_name, query, exc)
                has_errors = True
    return jobs, has_errors


def _compute_match_score(job, resume_skills):
    """Return 0-100 match % based on how many resume skills appear in job text."""
    if not resume_skills:
        return 0
    text = (job.get('title', '') + ' ' + job.get('description', '')).lower()
    matched = sum(1 for s in resume_skills if str(s).lower() in text)
    return round(matched * 100 / len(resume_skills))


@login_required
def job_list(request):
    jobs = Job.objects.all()
    filters = {
        'location': request.GET.get('location', '').strip(),
        'employment_type': request.GET.get('employment_type', '').strip(),
        'experience_level': request.GET.get('experience_level', '').strip(),
        'source': request.GET.get('source', '').strip(),
    }
    per_page = request.GET.get('per_page', '10')
    if per_page not in ('10', '20', '50'):
        per_page = '10'

    if filters['location']:
        jobs = jobs.filter(location__icontains=filters['location'])
    if filters['employment_type']:
        jobs = jobs.filter(employment_type__icontains=filters['employment_type'])
    if filters['experience_level']:
        jobs = jobs.filter(experience_level__icontains=filters['experience_level'])
    if filters['source']:
        jobs = jobs.filter(source__icontains=filters['source'])

    paginator = Paginator(jobs.order_by('-last_seen_at', '-id'), int(per_page))
    page_obj = paginator.get_page(request.GET.get('page'))

    resume = get_latest_analyzed_resume_for_user(request.user)
    resume_skills = list(resume.analysis.skills or [])[:8] if resume and hasattr(resume, 'analysis') else []

    return render(
        request,
        'jobs/job_list.html',
        {
            'jobs': page_obj.object_list,
            'page_obj': page_obj,
            'total_jobs': jobs.count(),
            'filters': filters,
            'per_page': per_page,
            'discovery_summary': request.GET.get('summary'),
            'has_resume': resume is not None,
            'resume_skills': resume_skills,
        },
    )


@login_required
@require_POST
def discover_jobs(request):
    try:
        saved_count, jobs, queries, location = discover_jobs_for_user(request.user)
    except JobDiscoveryError as error:
        messages.error(request, str(error))
        return render(
            request,
            'jobs/job_list.html',
            {
                'jobs': [],
                'page_obj': None,
                'total_jobs': 0,
                'discovery_summary': str(error),
                'queries': [],
                'location': '',
            },
        )
    except Exception:
        logger.exception('Unable to discover jobs for user %s.', request.user.pk)
        messages.error(request, 'Job search is temporarily unavailable. Please try again later.')
        return render(
            request,
            'jobs/job_list.html',
            {
                'jobs': [],
                'page_obj': None,
                'total_jobs': 0,
                'discovery_summary': 'Job search is temporarily unavailable. Please try again later.',
                'queries': [],
                'location': '',
            },
        )


    messages.success(request, f'{saved_count} jobs found')
    return render(
        request,
        'jobs/job_list.html',
        {
            'jobs': list(jobs),
            'page_obj': None,
            'total_jobs': saved_count,
            'discovery_ran': True,
            'discovery_summary': f'{saved_count} jobs found',
            'queries': queries,
            'location': location,
        },
    )


@login_required
def job_detail(request, pk):
    job = get_object_or_404(Job, pk=pk)
    safe_url = job.job_url if job.job_url.startswith(('http://', 'https://')) else ''

    application = JobApplication.objects.filter(user=request.user, job=job).first()
    resume = get_latest_analyzed_resume_for_user(request.user)
    match_score = None
    if application is not None and application.match_score is not None:
        match_score = application.match_score
    elif resume is not None and getattr(resume, 'analysis', None):
        match_score = calculate_match_score(
            job,
            list(resume.analysis.skills or []),
            list(resume.analysis.target_roles or []),
        )

    return render(
        request,
        'jobs/job_detail.html',
        {'job': job, 'safe_url': safe_url, 'application': application, 'match_score': match_score},
    )


@login_required
def search_jobs(request):
    """Live search against Adzuna with keyword + filters (fresher/experienced, type, location)."""
    keyword = request.GET.get('keyword', '').strip()
    location = request.GET.get('location', '').strip() or 'India'
    employment_type = request.GET.get('employment_type', '').strip()
    experience_level = request.GET.get('experience_level', '').strip()

    jobs = []
    error = None
    searched = bool(keyword)

    # Map fresher/experienced to Adzuna-compatible keyword modifiers
    exp_keyword_map = {
        'fresher': 'fresher entry level',
        'entry': 'fresher entry level',
        'experienced': 'experienced',
        'mid': 'mid level',
        'senior': 'senior',
    }
    exp_modifier = ''
    if experience_level:
        for key, val in exp_keyword_map.items():
            if key in experience_level.lower():
                exp_modifier = val
                break

    if keyword:
        full_query = f'{keyword} {exp_modifier}'.strip()
        raw_jobs, has_errors = _search_providers_concurrently(full_query, location)
        if has_errors and not raw_jobs:
            error = 'Search is temporarily unavailable. Please try again.'

        # ── POST-FETCH FILTERING ──────────────────────────────────────────────
        # External APIs return loosely matched results. We enforce strict
        # relevance here so users only see what they actually searched for.

        # 1. Keyword relevance: at least one significant keyword from the
        #    search query must appear in the job title, company, description, or category.
        keyword_words = [w.lower() for w in keyword.split() if len(w) > 2]
        if keyword_words:
            keyword_filtered = []
            for job in raw_jobs:
                haystack = (
                    (job.get('title') or '') + ' ' +
                    (job.get('company_name') or '') + ' ' +
                    (job.get('description') or '') + ' ' +
                    (job.get('category') or '')
                ).lower()
                if any(w in haystack for w in keyword_words):
                    keyword_filtered.append(job)
            raw_jobs = keyword_filtered

        # 2. Employment type filter: if the user selected Full-time / Part-time /
        #    Contract / Internship / Remote, filter out non-matching jobs.
        if employment_type and employment_type.lower() not in ('any', ''):
            emp_lower = employment_type.lower()
            type_filtered = []
            for job in raw_jobs:
                job_type = (job.get('employment_type') or '').lower()
                # Keep job if: type matches, or job has no type (unknown), or
                # "remote" is anywhere in type when filtering for remote
                if not job_type or emp_lower in job_type or job_type in emp_lower:
                    type_filtered.append(job)
            raw_jobs = type_filtered

        # 3. Experience level filter: keyword-based matching on title + description.
        #    Fresher/Entry → exclude jobs with senior/lead/head/director titles.
        #    Senior → only include jobs that mention senior-level keywords.
        exp_include_hints = {
            'fresher': ['fresher', 'entry level', 'entry-level', 'junior', 'trainee',
                        'graduate', 'intern', '0-1', '0-2', '0 to 1', 'fresh grad'],
            'entry':   ['fresher', 'entry level', 'entry-level', 'junior', 'trainee',
                        'graduate', 'intern', '0-1', '0-2', 'fresh grad'],
            'mid':     ['mid level', 'mid-level', 'associate', 'intermediate', '2-5', '3-5'],
            'senior':  ['senior', 'lead', 'principal', 'staff engineer', 'head of',
                        'director', 'vp ', '5+', '7+', '10+'],
            'experienced': ['senior', 'lead', 'experienced', 'principal', 'manager',
                            'director', '3+', '5+', '7+'],
        }
        # Words that disqualify a fresher/entry-level search
        senior_disqualifiers = ['senior', 'lead', 'head of', 'director', 'vp ',
                                 'principal', 'chief', 'staff engineer', 'manager']

        if experience_level:
            matched_key = next(
                (k for k in exp_include_hints if k in experience_level.lower()), None
            )
            if matched_key:
                hints = exp_include_hints[matched_key]
                exp_filtered = []
                is_fresher_filter = matched_key in ('fresher', 'entry')

                for job in raw_jobs:
                    title_lower = (job.get('title') or '').lower()
                    desc_lower = (job.get('description') or '').lower()
                    job_exp = (job.get('experience_level') or '').lower()

                    # If job already has an explicit experience_level, use it
                    if job_exp:
                        if matched_key.split()[0] in job_exp:
                            exp_filtered.append(job)
                        elif is_fresher_filter and any(s in job_exp for s in ['senior', 'mid', 'experienced']):
                            pass  # skip senior jobs for fresher search
                        else:
                            exp_filtered.append(job)
                        continue

                    # For fresher/entry: exclude jobs with senior indicators in title
                    if is_fresher_filter:
                        if any(d in title_lower for d in senior_disqualifiers):
                            continue  # skip this job

                    # Include if any hint keyword appears in title or description
                    if any(h in title_lower or h in desc_lower for h in hints):
                        exp_filtered.append(job)
                    elif not is_fresher_filter:
                        # For senior/mid/experienced: if no hints found but no
                        # disqualifiers either, still include (missing data)
                        exp_filtered.append(job)
                    # For fresher: only include if hints found OR no seniority keywords

                raw_jobs = exp_filtered

        # Attach experience_level label for display where still missing
        for job in raw_jobs:
            if experience_level and not job.get('experience_level'):
                job['experience_level'] = experience_level.title()

        jobs = raw_jobs

    # Get resume skills for match scoring
    resume_skills = []
    resume = get_latest_analyzed_resume_for_user(request.user)
    if resume and resume.analysis:
        resume_skills = list(resume.analysis.skills or [])

    # Attach match scores
    for job in jobs:
        job['match_score'] = _compute_match_score(job, resume_skills)

    # Sort by match score desc if we have skills
    if resume_skills:
        jobs.sort(key=lambda j: j.get('match_score', 0), reverse=True)

    return render(request, 'jobs/job_list.html', {
        'jobs': jobs,
        'live_results': True,
        'page_obj': None,
        'total_jobs': len(jobs),
        'filters': {
            'keyword': keyword,
            'location': location,
            'employment_type': employment_type,
            'experience_level': experience_level,
        },
        'has_resume': resume is not None,
        'resume_skills': resume_skills[:8],
        'error': error,
        'searched': searched,
    })


@login_required
def match_resume_jobs(request):
    """Find Adzuna jobs best matching the user's resume skills automatically."""
    resume = get_latest_analyzed_resume_for_user(request.user)
    if resume is None:
        messages.error(request, 'Please upload and analyze your resume first to use Resume Match.')
        return render(request, 'jobs/job_list.html', {
            'jobs': [], 'live_results': True, 'page_obj': None,
            'total_jobs': 0, 'filters': {}, 'has_resume': False,
            'resume_skills': [], 'is_resume_match': True,
            'error': 'No analyzed resume found. Please upload and analyze your resume first.',
        })

    analysis = resume.analysis
    analysis_data = {
        'target_roles': list(analysis.target_roles or []),
        'skills': list(analysis.skills or []),
        'keywords': list(analysis.keywords or []),
    }
    queries = generate_search_queries(analysis_data, limit=3)
    resume_skills = list(analysis.skills or [])

    profile = getattr(request.user, 'profile', None)
    location = getattr(profile, 'location', '') or 'India'

    all_jobs = []
    seen_ids = set()
    error = None

    def _fetch_for_query(q):
        res, has_errs = _search_providers_concurrently(q, location)
        return q, res, has_errs

    with ThreadPoolExecutor(max_workers=3) as executor:
        future_to_query = {executor.submit(_fetch_for_query, q): q for q in queries}
        for future in as_completed(future_to_query):
            try:
                q, results, has_errs = future.result()
                if has_errs:
                    error = 'Some searches failed. Showing partial results.'
                for job in results:
                    eid = str(job.get('external_id', ''))
                    prov = str(job.get('provider', ''))
                    key = f"{prov}_{eid}"
                    if eid and key not in seen_ids:
                        seen_ids.add(key)
                        job['match_score'] = _compute_match_score(job, resume_skills)
                        all_jobs.append(job)
            except Exception as exc:
                logger.exception('Resume match batch error: %s', exc)
                error = 'Some searches failed. Showing partial results.'

    all_jobs.sort(key=lambda j: j.get('match_score', 0), reverse=True)

    if not all_jobs and not error:
        error = f'No jobs found for your resume skills in "{location}". Try updating your profile location.'

    return render(request, 'jobs/job_list.html', {
        'jobs': all_jobs[:20],
        'live_results': True,
        'is_resume_match': True,
        'page_obj': None,
        'total_jobs': len(all_jobs),
        'filters': {'location': location},
        'has_resume': True,
        'resume_skills': resume_skills[:8],
        'resume_roles': list(analysis.target_roles or [])[:4],
        'resume_queries': queries,
        'error': error,
        'searched': True,
    })
