import json
import re

from django.conf import settings
from groq import APIConnectionError, APIStatusError, APITimeoutError, Groq, RateLimitError

from .prompts import COVER_LETTER_SYSTEM_PROMPT, RESUME_ANALYSIS_SYSTEM_PROMPT
from .validators import ANALYSIS_JSON_SCHEMA, InvalidAnalysisData, validate_analysis_data


MAX_RESUME_ANALYSIS_CHARS = 50000
MAX_JOB_DESCRIPTION_CHARS = 20000


class ResumeAnalysisError(Exception):
    pass


class AIServiceNotConfigured(ResumeAnalysisError):
    pass


class ResumeTextTooLarge(ResumeAnalysisError):
    pass


class AIAnalysisTimedOut(ResumeAnalysisError):
    pass


class AIRateLimited(ResumeAnalysisError):
    pass


class InvalidAIResponse(ResumeAnalysisError):
    pass


class GroqServiceUnavailable(ResumeAnalysisError):
    pass


class CoverLetterGenerationError(ResumeAnalysisError):
    pass


class JobDescriptionTooLarge(ResumeAnalysisError):
    pass


class MissingCandidateProfile(ResumeAnalysisError):
    pass


def normalize_resume_text(resume_text):
    normalized = re.sub(r'[ \t]+', ' ', resume_text)
    normalized = re.sub(r' *\n *', '\n', normalized)
    normalized = re.sub(r'\n{3,}', '\n\n', normalized).strip()
    if len(normalized) > MAX_RESUME_ANALYSIS_CHARS:
        raise ResumeTextTooLarge
    if not normalized:
        raise ResumeAnalysisError('The resume text is empty.')
    return normalized


class GroqResumeAnalyzer:
    def analyze_resume(self, resume_text):
        normalized_text = normalize_resume_text(resume_text)
        api_key = getattr(settings, 'GROQ_API_KEY', '')
        if not api_key:
            raise AIServiceNotConfigured

        client = Groq(api_key=api_key, timeout=30.0)
        try:
            response = client.chat.completions.create(
                model=settings.GROQ_MODEL,
                messages=[
                    {'role': 'system', 'content': RESUME_ANALYSIS_SYSTEM_PROMPT},
                    {'role': 'user', 'content': normalized_text},
                ],
                response_format={
                    'type': 'json_schema',
                    'json_schema': {
                        'name': 'resume_analysis',
                        'strict': True,
                        'schema': ANALYSIS_JSON_SCHEMA,
                    },
                },
                temperature=0,
                max_completion_tokens=4096,
            )
        except APITimeoutError as error:
            raise AIAnalysisTimedOut from error
        except RateLimitError as error:
            raise AIRateLimited from error
        except (APIConnectionError, APIStatusError) as error:
            raise GroqServiceUnavailable from error

        try:
            content = response.choices[0].message.content
            if not isinstance(content, str):
                raise InvalidAnalysisData('The response content is not text.')
            data = json.loads(content)
            return validate_analysis_data(data)
        except (IndexError, AttributeError, TypeError, json.JSONDecodeError, InvalidAnalysisData) as error:
            raise InvalidAIResponse from error


def normalize_job_description(job_description):
    normalized = re.sub(r'[ \t]+', ' ', job_description)
    normalized = re.sub(r' *\n *', '\n', normalized)
    normalized = re.sub(r'\n{3,}', '\n\n', normalized).strip()
    if len(normalized) > MAX_JOB_DESCRIPTION_CHARS:
        raise JobDescriptionTooLarge
    if not normalized:
        raise CoverLetterGenerationError('The job description is empty.')
    return normalized


def build_cover_letter_prompt(candidate_profile, job_description):
    normalized_description = normalize_job_description(job_description)
    profile = (candidate_profile or '').strip()
    if not profile:
        raise MissingCandidateProfile
    return (
        f'CANDIDATE PROFILE:\n{profile}\n\n'
        f'JOB DESCRIPTION:\n{normalized_description}'
    )


COVER_LETTER_JSON_SCHEMA = {
    'type': 'object',
    'properties': {
        'job_title': {'type': 'string'},
        'company_name': {'type': 'string'},
        'content': {'type': 'string'},
    },
    'required': ['job_title', 'company_name', 'content'],
    'additionalProperties': False,
}


class GroqCoverLetterWriter:
    def generate_cover_letter(self, candidate_profile, job_description):
        user_prompt = build_cover_letter_prompt(candidate_profile, job_description)
        api_key = getattr(settings, 'GROQ_API_KEY', '')
        if not api_key:
            raise AIServiceNotConfigured

        client = Groq(api_key=api_key, timeout=45.0)
        try:
            response = client.chat.completions.create(
                model=settings.GROQ_MODEL,
                messages=[
                    {'role': 'system', 'content': COVER_LETTER_SYSTEM_PROMPT},
                    {'role': 'user', 'content': user_prompt},
                ],
                response_format={
                    'type': 'json_schema',
                    'json_schema': {
                        'name': 'cover_letter',
                        'strict': True,
                        'schema': COVER_LETTER_JSON_SCHEMA,
                    },
                },
                temperature=0.4,
                max_completion_tokens=2048,
            )
        except APITimeoutError as error:
            raise AIAnalysisTimedOut from error
        except RateLimitError as error:
            raise AIRateLimited from error
        except (APIConnectionError, APIStatusError) as error:
            raise GroqServiceUnavailable from error

        try:
            content = response.choices[0].message.content
            if not isinstance(content, str):
                raise CoverLetterGenerationError('The response content is not text.')
            data = json.loads(content)
        except (IndexError, AttributeError, TypeError, json.JSONDecodeError) as error:
            raise InvalidAIResponse from error

        letter = data.get('content')
        if not isinstance(letter, str) or not letter.strip():
            raise InvalidAIResponse

        letter = normalize_cover_letter_body(letter)
        return {
            'job_title': _clean_optional_label(data.get('job_title')),
            'company_name': _clean_optional_label(data.get('company_name')),
            'content': letter,
        }


def _clean_optional_label(value):
    if not isinstance(value, str):
        return ''
    cleaned = value.strip()
    if not cleaned or cleaned.lower() in {'unknown', 'n/a', 'na', 'none', 'null', 'not specified'}:
        return ''
    return cleaned[:255]


def normalize_cover_letter_body(letter):
    """Strip markdown fences/labels the model may add and collapse whitespace."""
    body = letter.strip()
    body = re.sub(r'^```[a-zA-Z]*\s*', '', body)
    body = re.sub(r'\s*```$', '', body)
    body = re.sub(r'^\s*(?:#+\s*|[-*]\s+)+', '', body)
    paragraphs = [re.sub(r'[ \t]+', ' ', part).strip() for part in re.split(r'\n\s*\n', body)]
    paragraphs = [part for part in paragraphs if part]
    return '\n\n'.join(paragraphs)
