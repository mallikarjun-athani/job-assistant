"""Management command to evaluate active job alerts and create notifications."""

import logging
from django.core.management.base import BaseCommand
from notifications.models import JobAlert
from notifications.services import process_all_alerts

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Evaluate active job alerts and create notifications/emails for matching jobs'

    def add_arguments(self, parser):
        parser.add_argument(
            '--frequency',
            type=str,
            choices=[f.value for f in JobAlert.Frequency],
            default=None,
            help='Filter alerts by frequency (instant, daily, weekly)',
        )

    def handle(self, *args, **options):
        frequency = options.get('frequency')
        self.stdout.write(self.style.NOTICE(f'Running job alerts check (frequency={frequency or "all"})...'))
        
        alerts_count, matches_count = process_all_alerts(frequency=frequency)
        
        self.stdout.write(
            self.style.SUCCESS(
                f'Finished! Processed {alerts_count} alerts, generated notifications for {matches_count} matching jobs.'
            )
        )
