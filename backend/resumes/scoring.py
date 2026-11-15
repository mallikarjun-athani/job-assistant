"""Resume ATS scoring powered by the local VeriWorkly ATS Engine.

The engine runs entirely offline via a Node.js subprocess — no API key,
no network calls, and no external dependencies beyond Node.js ≥ 22.12.0 and
the ``@veriworkly/ats-engine`` npm package installed at the project root.

How it works
------------
Python base64-encodes the resume text (and optional job description) then
calls ``node ats_runner.mjs`` located at the project root.  The script returns
a JSON object on stdout which is parsed and normalised before being persisted
to the ``ResumeScore`` row.

Score fields returned by the engine
------------------------------------
readinessScore   — 0-100 overall ATS readiness score
jobMatchScore    — 0-100 keyword match against the job description (or null)
sections         — per-category breakdown (parse, contact, structure, …)
strengths        — list of positive observations
failed_checks    — issues that cost points (evidence + fix + score_impact)
prioritized_fixes — ordered list of the most impactful fixes to apply
matched_keywords — keywords found in both resume and job description
missing_keywords — keywords from the JD missing from the resume
"""
import base64
import json
import logging
import subprocess
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from .models import ResumeScore


logger = logging.getLogger(__name__)

# ── Paths ───────────────────────────────────────────────────────────────────

# Project root = two levels above this file (backend/resumes/scoring.py)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_RUNNER_PATH  = _PROJECT_ROOT / 'ats_runner.mjs'


# ── Exceptions ───────────────────────────────────────────────────────────────

class ResumeScoringError(Exception):
    """Base error for every resume scoring failure."""


class ResumeScoringNotConfigured(ResumeScoringError):
    """Raised when the Node.js runner or npm package cannot be found."""


class ResumeScoringFailed(ResumeScoringError):
    """Raised when the engine rejected the request or returned no score."""


# ── Configuration helper ─────────────────────────────────────────────────────

def is_resume_scoring_configured():
    """Return True when the local ATS runner and Node.js are available."""
    return _RUNNER_PATH.exists()


# ── Local engine client ──────────────────────────────────────────────────────

class VeriWorklyATSScorer:
    """Thin wrapper around the local @veriworkly/ats-engine Node.js runner."""

    def __init__(self, runner_path=None, timeout=None):
        self.runner_path = Path(runner_path) if runner_path else _RUNNER_PATH
        self.timeout = timeout if timeout is not None else getattr(
            settings, 'VERIWORKLY_ATS_TIMEOUT', 60
        )

    def score(self, resume_text, job_description=''):
        """Run the local ATS engine and return a normalised result dict.

        Args:
            resume_text: Plain text extracted from the resume.
            job_description: Optional job description for targeted matching.

        Returns:
            dict with keys: score, job_match_score, sections, strengths,
            failed_checks, prioritized_fixes, matched_keywords,
            missing_keywords, checks_passed, checks_total, word_count, raw.
        """
        if not self.runner_path.exists():
            raise ResumeScoringNotConfigured(
                f'ATS runner not found at {self.runner_path}. '
                'Run: npm install @veriworkly/ats-engine'
            )

        # Encode inputs to avoid any shell-quoting issues.
        resume_b64 = base64.b64encode(resume_text.encode('utf-8')).decode('ascii')
        cmd = ['node', str(self.runner_path), resume_b64]

        if job_description and job_description.strip():
            jd_b64 = base64.b64encode(
                job_description.strip().encode('utf-8')
            ).decode('ascii')
            cmd.append(jd_b64)

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                cwd=str(self.runner_path.parent),
            )
        except FileNotFoundError as error:
            raise ResumeScoringNotConfigured(
                'Node.js is not installed or not on PATH.'
            ) from error
        except subprocess.TimeoutExpired as error:
            raise ResumeScoringFailed(
                'ATS scoring timed out. The resume may be too large.'
            ) from error

        if result.returncode != 0:
            stderr = (result.stderr or '').strip()
            raise ResumeScoringFailed(
                f'ATS engine exited with code {result.returncode}. {stderr}'
            )

        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise ResumeScoringFailed(
                'ATS engine returned unreadable output.'
            ) from error

        overall_score = data.get('score')
        if overall_score is None:
            raise ResumeScoringFailed('ATS engine returned no score.')

        return {
            'score':             max(0, min(100, int(round(overall_score)))),
            'job_match_score':   data.get('job_match_score'),
            'sections':          data.get('sections', []),
            'strengths':         data.get('strengths', []),
            'failed_checks':     data.get('failed_checks', []),
            'prioritized_fixes': data.get('prioritized_fixes', []),
            'matched_keywords':  data.get('matched_keywords', []),
            'missing_keywords':  data.get('missing_keywords', []),
            'checks_passed':     data.get('checks_passed', 0),
            'checks_total':      data.get('checks_total', 0),
            'word_count':        data.get('word_count', 0),
            'raw':               data,
        }


# ── Main entry point ────────────────────────────────────────────────────────

def score_resume(resume, job_description='', scorer=None):
    """Score a stored resume and persist the result on its ``ResumeScore`` row.

    Never raises: failures are recorded on the row so the dashboard can explain
    what happened instead of breaking the upload or the page.
    """
    score_row, _ = ResumeScore.objects.get_or_create(resume=resume)
    score_row.status = ResumeScore.Status.PENDING
    score_row.job_description = job_description
    score_row.error  = ''
    score_row.save(update_fields=['status', 'job_description', 'error', 'updated_at'])

    if not resume.extracted_text or not resume.extracted_text.strip():
        return _mark_unavailable(score_row, 'The resume contains no text to score.')

    if not is_resume_scoring_configured():
        return _mark_unavailable(
            score_row,
            'ATS scoring is not set up yet. Run: npm install @veriworkly/ats-engine '
            'in the project root directory.',
        )

    try:
        result = (scorer or VeriWorklyATSScorer()).score(
            resume_text=resume.extracted_text,
            job_description=job_description,
        )
    except ResumeScoringError as error:
        logger.warning('Resume scoring failed for resume_id=%s: %s', resume.pk, error)
        score_row.status = ResumeScore.Status.FAILED
        score_row.error  = str(error)
        score_row.save(update_fields=['status', 'error', 'updated_at'])
        return score_row

    # Build a flat improvements list from failed_checks for template compatibility.
    improvements = [
        {
            'section': (fc.get('category') or 'General').title(),
            'message': fc.get('evidence', ''),
            'tips':    [fc['fix']] if fc.get('fix') else [],
        }
        for fc in (result.get('failed_checks') or [])
    ]

    score_row.status           = ResumeScore.Status.SCORED
    score_row.score            = result['score']
    score_row.sections         = result['sections']
    score_row.strengths        = result['strengths']
    score_row.improvements     = improvements
    score_row.suggested_summary = ''   # local engine does not produce rewrites
    score_row.raw              = result['raw']
    score_row.request_id       = ''
    score_row.credits_used     = None
    score_row.error            = ''
    score_row.scored_at        = timezone.now()
    score_row.save()

    logger.info(
        'Resume scoring completed for resume_id=%s with score %s.',
        resume.pk, score_row.score,
    )
    return score_row


def _mark_unavailable(score_row, reason):
    score_row.status = ResumeScore.Status.UNAVAILABLE
    score_row.error  = reason
    score_row.save(update_fields=['status', 'error', 'updated_at'])
    return score_row
