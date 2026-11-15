from django.core.management.base import BaseCommand
from jobs.services import fetch_latest_daily_jobs
from resumes.models import ResumeAnalysis


class Command(BaseCommand):
    help = 'Fetches fresh live jobs daily from job providers (Adzuna, Arbeitnow, Remotive) and updates the database.'

    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS('Starting daily job fetch from live providers...'))

        custom_queries = set(['Python Developer', 'Django Developer', 'Full Stack Developer', 'Software Engineer', 'React Developer'])
        for analysis in ResumeAnalysis.objects.all():
            if analysis.target_roles:
                for role in analysis.target_roles:
                    if role:
                        custom_queries.add(str(role).strip())
            if analysis.skills:
                for skill in list(analysis.skills)[:3]:
                    if skill:
                        custom_queries.add(str(skill).strip())

        query_list = list(custom_queries)[:8]
        saved_count = fetch_latest_daily_jobs(queries=query_list, location='India')
        self.stdout.write(self.style.SUCCESS(f'Successfully saved/updated {saved_count} jobs in the database.'))
