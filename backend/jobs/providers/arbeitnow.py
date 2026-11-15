"""
Arbeitnow provider – completely free, no API key required.
Returns international + remote jobs.
"""
import logging
from urllib.parse import urlencode

import requests

from .base import JobProvider

logger = logging.getLogger(__name__)

ARBEITNOW_URL = 'https://www.arbeitnow.com/api/job-board-api'


class ArbeitnowJobProvider(JobProvider):
    def search_jobs(self, query, location=None, page=1):
        if not query:
            return []
        try:
            params = {}
            if query:
                params['search'] = query
            if location and location.lower() not in ('india', 'in', ''):
                params['location'] = location
            resp = requests.get(
                f'{ARBEITNOW_URL}?{urlencode(params)}' if params else ARBEITNOW_URL,
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            jobs = data.get('data', [])

            # Pre-filter: at least one significant word from the query must
            # appear in the job title to avoid wildly irrelevant results.
            query_words = [w.lower() for w in query.split() if len(w) > 2]
            if query_words:
                jobs = [
                    j for j in jobs
                    if any(w in (j.get('title') or '').lower() for w in query_words)
                ]

            return [self.normalize_job(j) for j in jobs[:30]]
        except Exception as exc:
            logger.warning('Arbeitnow search failed for "%s": %s', query, exc)
            return []

    def normalize_job(self, raw):
        tags = raw.get('tags', [])
        employment_type = 'Full-time'
        if raw.get('remote'):
            employment_type = 'Remote'

        return {
            'provider': 'arbeitnow',
            'external_id': raw.get('slug', str(raw.get('id', ''))),
            'title': raw.get('title', 'Untitled Role'),
            'company_name': raw.get('company_name', 'Unknown Company'),
            'location': raw.get('location') or ('Remote' if raw.get('remote') else 'Worldwide'),
            'description': raw.get('description', '')[:500],
            'job_url': raw.get('url', ''),
            'employment_type': employment_type,
            'experience_level': '',
            'salary_min': None,
            'salary_max': None,
            'salary_currency': '',
            'category': ', '.join(tags[:3]) if tags else '',
            'source': 'Arbeitnow',
            'posted_at': str(raw.get('created_at') or '')[:10],
            'raw_data': raw,
            'source_icon': '🌐',
        }
