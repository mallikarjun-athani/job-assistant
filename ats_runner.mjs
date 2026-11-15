/**
 * VeriWorkly ATS Engine — local runner for Python subprocess.
 *
 * Usage:
 *   node ats_runner.mjs <resume_text_b64> [job_description_b64]
 *
 * Both arguments are Base64-encoded UTF-8 strings so that newlines / special
 * characters survive shell quoting.  The script writes a single JSON object to
 * stdout and exits 0 on success, 1 on error.
 */

import { check, DEFAULT_POLICY } from '@veriworkly/ats-engine';

function decodeArg(b64) {
    return Buffer.from(b64, 'base64').toString('utf8');
}

try {
    const resumeText = decodeArg(process.argv[2] || '');
    const jobDescription = process.argv[3] ? decodeArg(process.argv[3]) : '';

    const options = jobDescription ? { jobDescription } : {};
    const report = check(resumeText, DEFAULT_POLICY, options);

    // Normalise categories into a stable shape for Python
    const sections = (report.categories || []).map(cat => ({
        key: cat.category,
        label: cat.category.charAt(0).toUpperCase() + cat.category.slice(1),
        score: Math.round((cat.score / 100) * 100),   // already 0-100
        passed: cat.passed,
        total: cat.total,
        lost: cat.lost,
    }));

    const output = {
        score: Math.min(100, Math.max(0, Math.round(report.readinessScore ?? 0))),
        job_match_score: report.jobMatchScore != null
            ? Math.min(100, Math.max(0, Math.round(report.jobMatchScore)))
            : null,
        sections,
        strengths: (report.strengths || []),
        failed_checks: (report.failedChecks || []).map(c => ({
            id: c.id,
            category: c.category,
            severity: c.severity,
            evidence: c.evidence,
            fix: c.fix,
            score_impact: c.scoreImpact,
        })),
        prioritized_fixes: (report.prioritizedFixes || []),
        matched_keywords: (report.matchedKeywords || []),
        missing_keywords: (report.missingKeywords || []),
        advice: (report.advice || []),
        checks_passed: report.checksPassed ?? 0,
        checks_total: report.checksTotal ?? 0,
        word_count: report.wordCount ?? 0,
        engine: report.engine ?? 'veriworkly-local',
        version: report.version ?? '',
    };

    process.stdout.write(JSON.stringify(output));
    process.exit(0);
} catch (err) {
    process.stderr.write(String(err));
    process.exit(1);
}

