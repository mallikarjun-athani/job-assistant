from datetime import datetime, timezone

from django.conf import settings
from django.db import transaction
from django.utils import timezone as django_timezone

from .models import Job


class JobDiscoveryError(ValueError):
    pass


def _coerce_datetime(value):
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).replace('Z', '+00:00')
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    if dt.tzinfo is None:
        return django_timezone.make_aware(dt, timezone.utc)
    return dt.astimezone(timezone.utc)


def get_latest_resume_for_user(user):
    return user.resumes.order_by('-uploaded_at').select_related('analysis').first()


def get_latest_analyzed_resume_for_user(user):
    return (
        user.resumes.filter(analysis__isnull=False)
        .select_related('analysis')
        .order_by('-analysis__updated_at', '-uploaded_at')
        .first()
    )


def calculate_match_score(job, resume_skills=None, target_roles=None):
    """Return a 0-100 match % for a job based on resume skills and target roles."""
    text = f'{job.title} {job.description} {job.category} {job.location}'.lower()
    score = 0

    if resume_skills:
        skill_matches = sum(1 for skill in resume_skills if str(skill).lower() in text)
        score += round((skill_matches / max(1, len(resume_skills))) * 60)
    else:
        score += 30

    if target_roles:
        role_matches = sum(
            1
            for role in target_roles
            if str(role).lower() in text or any(word.lower() in text for word in str(role).split())
        )
        score += 35 if role_matches else 15
    else:
        score += 20

    return min(98, max(55, score))


def generate_search_queries(analysis_data, limit=None):
    max_queries = limit or getattr(settings, 'JOB_DISCOVERY_MAX_QUERIES', 5)
    candidates = []

    analysis = analysis_data if isinstance(analysis_data, dict) else {}

    def add_candidate(value):
        if value is None:
            return
        if isinstance(value, str):
            cleaned = ' '.join(value.split())
            if cleaned:
                candidates.append(cleaned)
            return
        if isinstance(value, dict):
            for key in ('job_title', 'title', 'role', 'name', 'position'):
                if key in value:
                    add_candidate(value.get(key))
            for key in ('skills', 'technologies'):
                if key in value:
                    add_candidate(value.get(key))
            return
        if isinstance(value, list):
            for item in value:
                add_candidate(item)

    for field in ('target_roles', 'experience'):
        add_candidate(analysis.get(field))

    for field in ('skills', 'keywords'):
        add_candidate(analysis.get(field))

    unique_queries = []
    seen = set()
    for candidate in candidates:
        key = candidate.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique_queries.append(candidate)
        if len(unique_queries) >= max_queries:
            break

    return unique_queries[:max_queries]


def discover_jobs_for_resume(resume, discovered_jobs, provider='adzuna'):
    if not discovered_jobs:
        return 0

    unique_jobs = []
    seen = set()
    for job_data in discovered_jobs:
        if not isinstance(job_data, dict):
            continue
        external_id = str(job_data.get('external_id') or job_data.get('id') or '').strip()
        if not external_id:
            continue
        key = (str(job_data.get('provider', provider)).strip() or provider, external_id)
        if key in seen:
            continue
        seen.add(key)
        unique_jobs.append(job_data)

    batch_now = django_timezone.now()
    with transaction.atomic():
        saved_count = 0
        for job_data in unique_jobs:
            normalized = dict(job_data)
            normalized.setdefault('provider', provider)
            normalized.setdefault('source', 'Adzuna')
            external_id = str(normalized.get('external_id') or normalized.get('id') or '').strip()
            if not external_id:
                continue
            location = normalized.get('location') or 'Remote'
            title = normalized.get('title') or 'Untitled Role'
            company_name = normalized.get('company_name') or 'Unknown Company'
            defaults = {
                'title': title,
                'company_name': company_name,
                'location': str(location),
                'description': normalized.get('description') or '',
                'job_url': normalized.get('job_url') or '',
                'employment_type': normalized.get('employment_type') or '',
                'experience_level': normalized.get('experience_level') or '',
                'salary_min': normalized.get('salary_min'),
                'salary_max': normalized.get('salary_max'),
                'salary_currency': normalized.get('salary_currency') or '',
                'category': normalized.get('category') or '',
                'source': normalized.get('source') or 'Adzuna',
                'posted_at': _coerce_datetime(normalized.get('posted_at')),
                'raw_data': normalized.get('raw_data') or normalized,
                # Explicitly set last_seen_at so it always updates even for
                # existing records (auto_now only fires on full .save() calls,
                # not on update_or_create when nothing else changes).
                'last_seen_at': batch_now,
            }
            Job.objects.update_or_create(
                provider=str(normalized.get('provider', provider)),
                external_id=external_id,
                defaults=defaults,
            )
            saved_count += 1
    return saved_count


def discover_jobs_for_user(user, provider=None):
    if provider is None:
        from .providers import AdzunaJobProvider, ArbeitnowJobProvider, RemotiveJobProvider
        provider = [AdzunaJobProvider(), ArbeitnowJobProvider(), RemotiveJobProvider()]
    else:
        if not isinstance(provider, list):
            provider = [provider]

    latest_resume = get_latest_resume_for_user(user)
    if latest_resume is None:
        raise JobDiscoveryError('Please upload a resume first.')

    resume = get_latest_analyzed_resume_for_user(user)
    if resume is None:
        raise JobDiscoveryError('Please analyze your resume before discovering jobs.')

    analysis = resume.analysis
    analysis_data = {
        'target_roles': list(analysis.target_roles or []),
        'skills': list(analysis.skills or []),
        'keywords': list(analysis.keywords or []),
    }
    queries = generate_search_queries(analysis_data)
    if not queries:
        raise JobDiscoveryError('No job search queries could be created from your resume.')

    profile = getattr(user, 'profile', None)
    profile_location = getattr(profile, 'location', '') if profile else ''
    location = ' '.join(str(profile_location or '').split()) or 'India'

    collected_jobs = []
    
    from concurrent.futures import ThreadPoolExecutor, as_completed
    def _fetch_from_provider(p, q, loc):
        return p.search_jobs(q, location=loc, page=1)

    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = []
        for query in queries:
            for p in provider:
                futures.append(executor.submit(_fetch_from_provider, p, query, location))
        
        for future in as_completed(futures):
            try:
                res = future.result()
                if res:
                    collected_jobs.extend(res)
            except Exception:
                pass

    saved_count = discover_jobs_for_resume(resume, collected_jobs, provider='auto')
    if saved_count == 0:
        raise JobDiscoveryError(
            f'No jobs were found for your current resume profile. Nothing matched the location "{location}". '
            'Try simplifying your profile location (e.g. use "Bengaluru" instead of a full address) and try again.'
        )
    jobs = Job.objects.order_by('-last_seen_at')[:20]
    return saved_count, jobs, queries, location


def fetch_latest_daily_jobs(queries=None, location='India'):
    """Fetch live jobs from all active providers into database."""
    if not queries:
        queries = ['Python Developer', 'Django Developer', 'Full Stack Developer', 'Software Engineer', 'React Developer']

    from .providers import AdzunaJobProvider, ArbeitnowJobProvider, RemotiveJobProvider
    providers = [AdzunaJobProvider(), ArbeitnowJobProvider(), RemotiveJobProvider()]

    collected_jobs = []
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _fetch_from_provider(p, q, loc):
        return p.search_jobs(q, location=loc, page=1)

    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = []
        for query in queries:
            for p in providers:
                futures.append(executor.submit(_fetch_from_provider, p, query, location))

        for future in as_completed(futures):
            try:
                res = future.result()
                if res:
                    collected_jobs.extend(res)
            except Exception:
                pass

    if collected_jobs:
        return discover_jobs_for_resume(None, collected_jobs, provider='auto')
    return 0

