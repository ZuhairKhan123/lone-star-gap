"""
On-demand "Deep Research" for a single ZIP code via the Gemini API with
Search grounding. Given a Census-derived ranking of ZIPs, this button
does the "narrow and deep" complement: real named competitors,
review-informed context, and a feasibility verdict grounded in both live
web search and the Census numbers already computed for this ZIP.

Requires GEMINI_API_KEY -- free at https://aistudio.google.com/app/apikey.
Free tier covers Flash/Flash-Lite models; Search grounding has a free
monthly allowance before per-query billing kicks in (check current
numbers at https://ai.google.dev/gemini-api/docs/pricing -- this has
changed more than once in 2026, don't treat any fixed number as permanent).

Reliability notes (added after real-world 503 and empty-response reports):
- Gemini's shared free-tier capacity genuinely gets overloaded (HTTP 503,
  "UNAVAILABLE") -- this is Google's own infrastructure being busy, not a
  bug in this code, and it explicitly says "usually temporary." Retried
  automatically with backoff before giving up.
- A response can come back with candidates but no final text if the
  model spent its token budget on search steps before writing the
  summary (finishReason: MAX_TOKENS). An explicit, generous
  maxOutputTokens is set to reduce this, and if it still happens, the
  error message says so specifically instead of a generic "empty
  response" -- that distinction matters for knowing whether to retry
  or shorten the prompt.
"""

import time
import requests

import config

GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

_MAX_RETRIES = 3
_BACKOFF_BASE_SECONDS = 2


def research_zip(zip_code: str, business_label: str, census_context: dict) -> dict:
    """
    Returns {"narrative": str, "model": str}. Raises RuntimeError with a
    real, specific reason on failure -- never silently returns empty or
    fabricated content.
    """
    if not config.GEMINI_API_KEY:
        raise RuntimeError(
            "GEMINI_API_KEY is not set."
        )

    context_lines = "\n".join(f"- {k}: {v}" for k, v in census_context.items() if v is not None)

    prompt = f"""You are doing real estate / small business site-selection research for ZIP code {zip_code} in Texas, specifically for: {business_label}.

Known verified statistics for this ZIP (from US Census Bureau data):
{context_lines}

Using web search, find REAL, currently-operating competitor businesses of this type in or near this ZIP code. For each one you find, note its actual name and approximate location/distance from this ZIP. Look for review sentiment (Google/Yelp) if available. Then give a clear feasibility verdict (e.g. "Highly Unfeasible", "Unnecessary due to existing hubs", "Justified", "Strong opportunity") with your reasoning, weighing the verified demographic numbers above against what you find about existing competition and community context.

IMPORTANT -- be especially careful and conservative about ONE specific type of claim: stating that a competitor is located "directly within" or "inside" this exact ZIP code ({zip_code}), as opposed to nearby in an adjacent one. This is the single claim most likely to flip your feasibility verdict, so it needs the highest bar of confidence, not the same treatment as a general "nearby" competitor. Only state a business is directly within this ZIP if the address you found clearly maps to it. If you are not genuinely confident of a business's exact ZIP code, say it is "in the area" or "nearby" and give your best distance estimate instead of asserting it is inside {zip_code} specifically. Do not round up your confidence to make the verdict cleaner.

Be concrete and specific -- real business names, real streets/roads, real distances where you can find them. If you cannot find reliable information, say so plainly rather than guessing. Do not include a list of sources, citations, or footnote markers in your response -- write in plain prose only. Keep the response to 2-3 short paragraphs. Use plain text only."""

    url = GEMINI_API_URL.format(model=config.GEMINI_MODEL)
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"maxOutputTokens": config.GEMINI_MAX_OUTPUT_TOKENS},
    }
    headers = {
        "x-goog-api-key": config.GEMINI_API_KEY,
        "Content-Type": "application/json",
    }

    last_error = None
    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            resp = requests.post(url, json=body, headers=headers, timeout=90)
        except requests.RequestException as e:
            last_error = f"Gemini API request failed: {e}"
            time.sleep(_BACKOFF_BASE_SECONDS * attempt)
            continue

        if resp.status_code == 429:
            # A 429 can mean two very different things, and Google's own
            # error message tells you which -- retrying blindly for both
            # was a real bug: a per-minute rate limit clears in seconds,
            # but "exceeded your current quota, check your plan and
            # billing" means a daily/monthly cap has been hit and will
            # NOT clear within a few retries, no matter how long you wait
            # in this call. Check the message text rather than assuming.
            error_text = resp.text
            is_quota_exhausted = "billing" in error_text.lower() or "check your plan" in error_text.lower()

            if is_quota_exhausted:
                raise RuntimeError(
                    "Gemini API quota exhausted (HTTP 429: \"exceeded your current quota\"). "
                    "This is NOT a transient issue -- retrying won't help until the quota resets. "
                    "This is most likely the free tier's daily request limit (1,500/day as of "
                    "current pricing) or the Search-grounding-specific monthly allowance, both of "
                    "which reset on a schedule retries can't shortcut. Check your LIVE quota status "
                    "at https://ai.dev/rate-limit (this shows your actual current usage, not a "
                    "generic number) and rate-limit docs at "
                    "https://ai.google.dev/gemini-api/docs/rate-limits. If you're hitting this "
                    "often, consider POI_PROVIDER or DEEP_RESEARCH_PROVIDER=anthropic as an "
                    "alternative, or upgrading to a paid Gemini tier. "
                    f"Raw response: {error_text[:300]}"
                )
            # Otherwise treat as a short-lived per-minute rate limit -- retry makes sense.
            last_error = f"Gemini API returned HTTP 429 (rate limited): {error_text[:300]}"
            if attempt < _MAX_RETRIES:
                time.sleep(_BACKOFF_BASE_SECONDS * attempt)
                continue
            raise RuntimeError(
                f"Gemini API rate-limited this request (HTTP 429) and did not recover after "
                f"{_MAX_RETRIES} attempts. Try again in a minute. Last response: {error_text[:300]}"
            )

        if resp.status_code == 503:
            last_error = f"Gemini API returned HTTP 503: {resp.text[:300]}"
            if attempt < _MAX_RETRIES:
                time.sleep(_BACKOFF_BASE_SECONDS * attempt)
                continue
            raise RuntimeError(
                f"Gemini's API is temporarily overloaded (HTTP 503) and did not recover after "
                f"{_MAX_RETRIES} attempts. This is Google's shared capacity being busy, not an "
                f"error in this app -- their own message says it's usually temporary. Try again "
                f"in a minute. Last response: {resp.text[:300]}"
            )

        if resp.status_code != 200:
            raise RuntimeError(f"Gemini API returned HTTP {resp.status_code}: {resp.text[:400]}")

        try:
            data = resp.json()
        except ValueError:
            raise RuntimeError(f"Gemini API did not return valid JSON: {resp.text[:300]}")

        candidates = data.get("candidates", [])
        if not candidates:
            feedback = data.get("promptFeedback", {})
            raise RuntimeError(f"Gemini API returned no candidates (promptFeedback: {feedback})")

        finish_reason = candidates[0].get("finishReason", "")
        parts = candidates[0].get("content", {}).get("parts", [])
        # Gemini 3.5 Flash defaults to "thinking" mode, which can return an
        # internal draft/reasoning part (marked "thought": true) alongside
        # the final answer part. Concatenating every text part regardless
        # -- the original bug here -- pulled that unedited draft text in
        # too, producing duplicated paragraphs and raw, unresolved
        # "[cite: N]" citation markers that are meant to be reconciled
        # against groundingSupports metadata, not shown as literal text.
        # Only the non-thought parts are the actual answer.
        text_parts = [p["text"] for p in parts if "text" in p and not p.get("thought")]
        narrative = "\n\n".join(text_parts).strip()

        # Defensive cleanup: strip any stray "[cite: ...]" markers that
        # still leak through (a safety net, not the primary fix above).
        import re
        narrative = re.sub(r"\[cite:\s*[\d,\s]+\]?", "", narrative).strip()
        narrative = re.sub(r"\n{3,}", "\n\n", narrative)

        if not narrative:
            if finish_reason == "MAX_TOKENS":
                raise RuntimeError(
                    "Gemini used its entire output budget on search steps and never wrote a final "
                    "summary (finishReason: MAX_TOKENS). This is a token-budget issue, not a safety "
                    "block or overload -- if this keeps happening, the prompt may need to be more "
                    "concise, or maxOutputTokens raised further."
                )
            safety_ratings = candidates[0].get("safetyRatings", [])
            raise RuntimeError(
                f"Gemini API returned no text content (finishReason: {finish_reason or 'unknown'}"
                f"{', safetyRatings: ' + str(safety_ratings) if safety_ratings else ''})."
            )

        if finish_reason == "MAX_TOKENS":
            # A real bug found in practice: a response can have SOME real
            # text (unlike the empty case above) but still get cut off
            # mid-sentence with no feasibility verdict at all if the
            # token budget ran out partway through writing the answer.
            # Surface that clearly instead of silently showing an
            # incomplete result as if it were complete.
            narrative += (
                "\n\n[Note: this response was cut off before completion. Try again at a later time"
            )

        return {"narrative": narrative, "model": config.GEMINI_MODEL, "provider": "gemini"}

    raise RuntimeError(last_error or "Gemini API failed for an unknown reason after retries.")
