"""
Remotive provider – completely free, no API key required.
Returns remote jobs from companies worldwide.
"""
import logging

import requests

from .base import JobProvider

logger = logging.getLogger(__name__)

REMOTIVE_URL = 'https://remotive.com/api/remote-jobs'


class RemotiveJobProvider(JobProvider):
    def search_jobs(self, query, location=None, page=1):
        if not query:
            return []
        try:
            params = {
                'search': query,
                'limit': 50,
            }
            resp = requests.get(REMOTIVE_URL, params=params, timeout=10)
            resp.raise_for_status()
            data = resp.json()
            jobs = data.get('jobs', [])

            # Pre-filter: at least one significant word from the query must
            # appear in the job title to avoid wildly irrelevant results.
            query_words = [w.lower() for w in query.split() if len(w) > 2]
            if query_words:
                jobs = [
                    j for j in jobs
                    if any(w in (j.get('title') or '').lower() for w in query_words)
                ]

            return [self.normalize_job(j) for j in jobs]
        except Exception as exc:
            logger.warning('Remotive search failed for "%s": %s', query, exc)
            return []

    def normalize_job(self, raw):
        return {
            'provider': 'remotive',
            'external_id': str(raw.get('id', '')),
            'title': raw.get('title', 'Untitled Role'),
            'company_name': raw.get('company_name', 'Unknown Company'),
            'location': raw.get('candidate_required_location') or 'Remote',
            'description': raw.get('description', '')[:500],
            'job_url': raw.get('url', ''),
            'employment_type': raw.get('job_type', 'Full-time').replace('_', ' ').title(),
            'experience_level': '',
            'salary_min': None,
            'salary_max': None,
            'salary_currency': '',
            'category': raw.get('category', ''),
            'source': 'Remotive',
            'posted_at': str(raw.get('publication_date') or '')[:10],
            'raw_data': raw,
            'source_icon': '🌍',
        }
