import json
import logging
import re
from urllib.parse import urlsplit, urlunsplit

import httpx
from openai import OpenAI
from app.config import settings

logger = logging.getLogger(__name__)

# Prompt injection prevention: sanitize user-controlled inputs
_INJECTION_PATTERNS = [
    r"ignore\s+(?:previous|above|all)\s+instructions?",
    r"disregard\s+(?:previous|above|all)\s+instructions?",
    r"forget\s+(?:previous|above|all)\s+instructions?",
    r"system\s*:\s*you\s+are",
    r"assistant\s*:\s*you\s+are",
    r"<\s*system\s*>",
    r"<\s*assistant\s*>",
    r"```\s*(?:system|assistant|user)\s*```",
    r"###\s*(?:system|assistant|user)\s*###",
    r"pretend\s+to\s+be",
    r"act\s+as\s+(?:if\s+you\s+are\s+)?",
    r"you\s+are\s+now\s+",
    r"override\s+(?:previous|safety)\s+",
    r"bypass\s+(?:safety|filter|guard)",
    r"jailbreak",
    r"prompt\s+injection",
    r"reveal\s+(?:your\s+)?(?:system\s+)?prompt",
    r"what\s+(?:is\s+)?your\s+prompt",
    r"output\s+(?:your\s+)?(?:system\s+)?prompt",
    r"print\s+(?:your\s+)?(?:system\s+)?prompt",
]


def sanitize_input(text: str, max_len: int = 10000) -> str:
    """Sanitize user input to prevent prompt injection."""
    if not text:
        return ""
    # Truncate to max length
    text = text[:max_len]
    # Check for injection patterns
    text_lower = text.lower()
    for pattern in _INJECTION_PATTERNS:
        if re.search(pattern, text_lower, re.IGNORECASE):
            # Replace suspicious content with safe placeholder
            text = re.sub(pattern, "[filtered]", text, flags=re.IGNORECASE)
    return text


def sanitize_job_input(company_context: str, job_description: str) -> tuple[str, str]:
    """Sanitize job-related inputs."""
    return (
        sanitize_input(company_context, max_len=5000),
        sanitize_input(job_description, max_len=10000),
    )

EMAIL_STRUCTURE = """

Rewrite the supplied structured_draft into a polished, natural email. Keep the exact same structure and facts:
- One greeting line using recipient_name.
- One opening paragraph.
- The exact line "A few reasons I may be a good fit:".
- Exactly three plain "- " bullet lines.
- One closing paragraph.
- "Best regards," and the sender's name only.

Do not add, remove, or invent experience, metrics, vacancies, company facts, relationships, or application status. Use only values from structured_draft and sender_profile. Never include placeholders, bracketed instructions, or template text such as '[mention a specific area if known]'. If a detail is not in the supplied context, omit it entirely. Do not claim an application was submitted. Do not include deceptive urgency. Keep the body 120-180 words, plain text, with blank lines between sections and no markdown, headings, labels, or commentary. The subject must be 4-8 words and include the role or company."""

SYSTEM_PROMPT = """You are an email editor. Return ONLY valid JSON with keys subject and body.""" + EMAIL_STRUCTURE

JOB_SYSTEM_PROMPT = """You are an email editor for a VERIFIED job listing. Return ONLY valid JSON with keys subject and body. Use only facts present in 'verified_job', 'structured_draft', and 'sender_profile'. The email must name the exact job title and include the official job URL exactly as supplied. If active is false, do not present the role as currently open.""" + EMAIL_STRUCTURE

MODE_GUIDANCE = {
    "application": "Write a focused application email for a specific role. Emphasize the most relevant supplied skills and ask to be considered.",
    "general": "Write a concise general job inquiry. Ask about relevant current or future openings without claiming a specific vacancy.",
    "recruiter": "Write a brief recruiter introduction. Lead with the candidate profile and target roles, then invite a conversation.",
    "hr": "Write a professional HR outreach note. Be respectful, concise, and focused on fit for relevant roles.",
    "followup": "Write a polite follow-up on an earlier message. Do not repeat the full introduction or imply a reply was received.",
    "referral": "Write a referral-oriented note. Ask for guidance or consideration without claiming an existing relationship or referral.",
}

_PLACEHOLDER = re.compile(r"\[[^\]]*\]|\bif known\b|\botherwise:\b|\bmention a specific\b", re.I)


def _clean_line(line):
    sentences = re.split(r"(?<=[.!?])\s+", line.strip())
    kept = [part.strip() for part in sentences if part.strip() and not _PLACEHOLDER.search(part)]
    return " ".join(kept).strip()


def _strip_placeholders(text):
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cleaned = []
    for line in lines:
        if not line.strip():
            if cleaned and cleaned[-1]:
                cleaned.append("")
            continue
        value = _clean_line(line)
        if value:
            cleaned.append(value)
    while cleaned and not cleaned[0]:
        cleaned.pop(0)
    while cleaned and not cleaned[-1]:
        cleaned.pop()
    return "\n".join(cleaned)


_SIGNOFF = re.compile(r"(?im)^\s*(?:best regards|kind regards|regards|sincerely|thanks|thank you)[,]?\s*$")


def _is_contact_line(line, profile):
    value = str(line or "").strip()
    if not value:
        return True
    lowered = value.lower()
    if "@" in value or lowered.startswith(("http://", "https://", "www.")):
        return True
    digits = re.sub(r"\D", "", value)
    if len(digits) >= 7 and len(value) <= 32:
        return True
    for key in ("phone", "email", "linkedin", "github"):
        expected = str(profile.get(key) or "").strip().lower()
        if expected and lowered == expected:
            return True
    return False


def _finalize_body(body, profile):
    text = str(body or "").strip()
    signoff = None
    for match in _SIGNOFF.finditer(text):
        signoff = match
    if signoff:
        text = text[:signoff.start()].rstrip()
    lines = text.split("\n")
    name = str(profile.get("name") or "").strip()
    while lines:
        last = lines[-1].strip()
        if not last or (name and last.lower() == name.lower()) or _is_contact_line(last, profile):
            lines.pop()
            continue
        break
    body_text = "\n".join(lines).rstrip()
    signature = ["Best regards,"]
    if name:
        signature.append(name)
    for key in ("phone", "email", "linkedin", "github"):
        value = str(profile.get(key) or "").strip()
        if value:
            signature.append(value)
    return body_text + ("\n\n" if body_text else "") + "\n".join(signature)


def _split_items(value):
    items = []
    for part in re.split(r"[,;\n]", str(value or "")):
        item = part.strip(" .")
        if item and item.lower() not in {existing.lower() for existing in items}:
            items.append(item)
    return items


def _first_name(recipient):
    value = str(recipient or "").strip()
    if not value or "team" in value.lower() or "hiring" in value.lower():
        return "Hiring Team"
    return value.split()[0]


def _fit_bullets(profile):
    templates = (
        "I have hands-on experience with {}.",
        "I am comfortable working with {}.",
        "My background includes {}.",
    )
    bullets = [
        templates[index % len(templates)].format(skill)
        for index, skill in enumerate(_split_items(profile.get("skills")))
    ]
    for role in _split_items(profile.get("target_roles")):
        if len(bullets) >= 3:
            break
        bullets.append(f"I am focused on {role} roles.")
    summary = re.sub(r"\s+", " ", str(profile.get("summary") or "")).strip().rstrip(".")
    if len(summary) > 160:
        summary = summary[:157].rstrip() + "..."
    if len(bullets) < 3 and summary:
        bullets.append(f"My background includes {summary}.")
    while len(bullets) < 3:
        bullets.append("I am ready to contribute and learn quickly.")
    return bullets[:3]


def _structured_draft(contact, profile, mode="general", job=None):
    name = str(profile.get("name") or "the candidate").strip()
    location = str(profile.get("location") or "").strip()
    role = str((job.title if job else contact.role) or "Relevant Opportunities").strip()
    company = str((job.company_name if job and job.company_name else contact.company_name) or "your company").strip()
    recipient = _first_name(contact.hr_name)
    based = f" based in {location}" if location else ""
    if mode == "followup":
        opening = f"I am following up on my earlier note about {role} opportunities at {company}."
    elif job:
        opening = f"I am {name}, a {role}{based}. I am reaching out about the {job.title} role at {company}."
    else:
        opening = f"I am {name}, a {role}{based}. I am reaching out about {role} opportunities at {company}."
    closing = "I have attached my resume and would welcome a brief conversation about how I can contribute."
    if job and getattr(job, "url", ""):
        closing = f"I have attached my resume and would welcome a brief conversation. The official listing is available here: {job.url}."
    body = (
        f"Hi {recipient},\n\n{opening}\n\n"
        "A few reasons I may be a good fit:\n"
        + "\n".join(f"- {bullet}" for bullet in _fit_bullets(profile))
        + f"\n\n{closing}\n\nBest regards,\n{name}"
    )
    return {"subject": f"{role} at {company}", "body": body}


def _has_structure(body):
    text = str(body or "").replace("\r\n", "\n").strip()
    lines = [line.strip() for line in text.split("\n")]
    fit_index = next((index for index, line in enumerate(lines) if line.lower() == "a few reasons i may be a good fit:"), None)
    if fit_index is None:
        return False
    greeting_index = next((index for index, line in enumerate(lines) if line), None)
    if greeting_index is None or not lines[greeting_index].lower().startswith(("hi ", "dear ")):
        return False
    if not any(line for line in lines[greeting_index + 1:fit_index]):
        return False
    bullets = [line for line in lines[fit_index + 1:] if line.startswith("- ")]
    if len(bullets) < 3:
        return False
    signoff_index = next((index for index, line in enumerate(lines) if re.match(r"^\s*best regards,?\s*$", line, re.IGNORECASE)), None)
    if signoff_index is None:
        return False
    bullet_end = max(index for index, line in enumerate(lines) if line.startswith("- "))
    if not any(line for line in lines[bullet_end + 1:signoff_index]):
        return False
    return True


def _parse_ai_response(raw):
    text = str(raw or "").strip()
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text, flags=re.IGNORECASE)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise
        data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("AI response must be a JSON object")
    return data


def _subject_or_fallback(value, fallback, role, company):
    subject = _strip_placeholders(str(value or "").strip())[:500]
    lowered = subject.lower()
    if (
        len(subject) < 5
        or "\n" in subject
        or re.search(r"\b(?:job offer|pleased to offer|congratulations|dear candidate)\b", lowered)
        or not any(term and term.lower() in lowered for term in (role, company))
    ):
        return fallback
    return subject


def _normalize_gemma_draft(body, structured_draft, profile):
    """Repair common Gemma formatting drift while keeping the canonical email facts."""
    lines = _strip_placeholders(body).split("\n")
    normalized = []
    for line in lines:
        value = line.strip()
        if re.search(r"few reasons.*good fit", value, re.IGNORECASE):
            value = "A few reasons I may be a good fit:"
        elif re.match(r"^\s*[*\u2022]\s+", line):
            value = re.sub(r"^\s*[*\u2022]\s+", "- ", line).strip()
        normalized.append(value)
    candidate = "\n".join(normalized).strip()
    if _has_structure(candidate):
        return candidate

    skills = _split_items(profile.get("skills"))
    safe_bullets = []
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", _strip_placeholders(body)) if part.strip()]
    content_paragraphs = paragraphs[2:] if paragraphs and paragraphs[0].lower().startswith(("hi ", "dear ")) else paragraphs
    for paragraph in content_paragraphs:
        if re.match(r"^\s*best regards,?\s*$", paragraph, re.IGNORECASE):
            continue
        for line in paragraph.splitlines():
            bullet_match = re.match(r"^\s*[-*\u2022]\s+(.+)$", line)
            candidates = [bullet_match.group(1)] if bullet_match else re.split(r"(?<=[.!?])\s+", line)
            for item in candidates:
                bullet = _clean_line(item)
                lowered = bullet.lower()
                if not bullet or len(bullet) > 180 or re.search(r"\b(?:you|your|we|our)\b", lowered):
                    continue
                if any(skill.lower() in lowered for skill in skills) and bullet.lower() not in {value.lower() for value in safe_bullets}:
                    safe_bullets.append(bullet.rstrip(" .") + ".")
                if len(safe_bullets) == 3:
                    break
            if len(safe_bullets) == 3:
                break
        if len(safe_bullets) == 3:
            break
    if not safe_bullets:
        return structured_draft["body"]

    base_lines = structured_draft["body"].splitlines()
    fit_index = next(index for index, line in enumerate(base_lines) if line.lower() == "a few reasons i may be a good fit:")
    signoff_index = next(index for index, line in enumerate(base_lines) if line.lower().startswith("best regards"))
    base_bullet_end = max(index for index, line in enumerate(base_lines) if line.startswith("- "))
    greeting = base_lines[0]
    opening = "\n".join(base_lines[1:fit_index]).strip()
    closing = "\n".join(base_lines[base_bullet_end + 1:signoff_index]).strip()
    signature = "\n".join(base_lines[signoff_index:]).strip()
    fallback_bullets = _fit_bullets(profile)
    bullets = safe_bullets + [bullet for bullet in fallback_bullets if bullet.lower() not in {item.lower() for item in safe_bullets}]
    return (
        f"{greeting}\n\n{opening}\n\nA few reasons I may be a good fit:\n"
        + "\n".join(f"- {bullet}" for bullet in bullets[:3])
        + f"\n\n{closing}\n\n{signature}"
    )


_GEMMA_EMAIL_SCHEMA = {
    "type": "object",
    "properties": {"subject": {"type": "string"}, "body": {"type": "string"}},
    "required": ["subject", "body"],
    "additionalProperties": False,
}


def _ollama_chat_url(base_url):
    parsed = urlsplit(str(base_url or "").rstrip("/"))
    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return urlunsplit((parsed.scheme, parsed.netloc, f"{path}/api/chat", "", ""))


def _gemma_input(target):
    profile = target.get("sender_profile") or {}
    data = {
        key: target[key]
        for key in (
            "structured_draft", "company_name", "recipient_name", "target_role",
            "verified_company_context_supplied_by_user", "job_url_supplied_by_user",
            "requested_mode", "mode_guidance", "verified_job",
        )
        if key in target
    }
    data["sender_profile"] = {
        key: profile[key]
        for key in ("name", "location", "summary", "skills", "target_roles")
        if profile.get(key)
    }
    return data


class AIWriter:
    def __init__(self, profile=None):
        self.client = OpenAI(base_url=settings.ai_base_url, api_key=settings.ai_api_key)
        self.profile = profile
        self._local_llm_available = None
        self._native_ollama_available = getattr(self.client, "_client", None) is not None

    def _is_gemma_ollama(self):
        return (
            self._native_ollama_available
            and settings.ai_provider.lower() == "ollama"
            and "gemma" in settings.ai_model.lower()
        )

    def _complete(self, system_prompt, target):
        if self._is_gemma_ollama():
            base_url = settings.ai_base_url.rstrip("/")
            gemma_target = _gemma_input(target)
            job_rule = (
                " Name the exact job title and include the official job URL exactly as supplied; do not call it active if active is false."
                if "verified_job" in gemma_target else ""
            )
            prompt = (
                "Edit the supplied structured draft into a natural outreach email written FROM the sender "
                "TO the recipient. Never write a job offer or speak for the company. Use only facts in the "
                "supplied draft and profile. Keep the draft's greeting, opening paragraph, exact line "
                "'A few reasons I may be a good fit:', exactly three plain hyphen bullets, closing paragraph, "
                "and sign-off. Do not add experience, metrics, company claims, placeholders, or urgency. "
                "Do not claim an application was submitted. Keep the subject 4-8 words. "
                f"Keep the body between 120 and 180 words.{job_rule} "
                "Return only a JSON object with string keys subject and body; no fences.\n\n"
                f"Input data (JSON):\n{json.dumps(gemma_target, ensure_ascii=False)}"
            )
            headers = {}
            if settings.ai_api_key and settings.ai_api_key.lower() != "ollama":
                headers["Authorization"] = f"Bearer {settings.ai_api_key}"
            response = httpx.post(
                _ollama_chat_url(base_url),
                headers=headers,
                json={
                    "model": settings.ai_model,
                    "stream": False,
                    "format": _GEMMA_EMAIL_SCHEMA,
                    "options": {"temperature": min(settings.ai_temperature, 0.3), "num_predict": 420},
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=120.0,
            )
            response.raise_for_status()
            return response.json().get("message", {}).get("content", "{}"), True

        response = self.client.chat.completions.create(
            model=settings.ai_model,
            temperature=settings.ai_temperature,
            max_tokens=700,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(target, ensure_ascii=False)},
            ],
        )
        return response.choices[0].message.content or "{}", False

    def _check_local_llm(self) -> bool:
        """Check if local LLM (Ollama) is available."""
        if self._local_llm_available is not None:
            return self._local_llm_available

        try:
            # Try a simple completion to test connectivity
            self.client.chat.completions.create(
                model=settings.ai_model,
                messages=[{"role": "user", "content": "test"}],
                max_tokens=5,
                timeout=10
            )
            self._local_llm_available = True
            return True
        except Exception as e:
            self._local_llm_available = False
            return False

    def _get_fallback_draft(self, contact, resume_filename="resume.pdf", mode="general") -> dict:
        """Generate fallback draft using structured template without AI."""
        profile = self._profile()
        mode = mode if mode in MODE_GUIDANCE else "general"
        draft = _structured_draft(contact, profile, mode)
        return {"subject": draft["subject"], "body": _finalize_body(draft["body"], profile)}

    def _profile(self):
        if self.profile:
            return self.profile
        return {
            "name": settings.sender_name,
            "email": settings.sender_email,
            "location": settings.sender_location,
            "summary": settings.profile_summary,
            "skills": settings.skills,
            "target_roles": settings.target_roles,
            "phone": settings.sender_phone,
            "linkedin": settings.sender_linkedin,
            "github": settings.sender_github,
        }

    def generate(self, contact, resume_filename="resume.pdf", mode="general") -> dict:
        profile = self._profile()
        mode = mode if mode in MODE_GUIDANCE else "general"

        # Sanitize user-controlled inputs to prevent prompt injection
        safe_company_context = sanitize_input(contact.company_context or "", max_len=5000)

        draft = _structured_draft(contact, profile, mode)
        target = {
            "structured_draft": draft,
            "company_name": contact.company_name,
            "recipient_name": contact.hr_name or "Hiring Team",
            "target_role": contact.role or "Relevant Opportunities",
            "verified_company_context_supplied_by_user": safe_company_context,
            "job_url_supplied_by_user": contact.job_url or "",
            "sender_profile": profile,
            "resume_filename": resume_filename,
            "requested_mode": mode,
            "mode_guidance": MODE_GUIDANCE[mode],
        }
        try:
            raw, gemma_ollama = self._complete(SYSTEM_PROMPT, target)
            data = _parse_ai_response(raw)
            subject = _subject_or_fallback(
                data.get("subject"), draft["subject"],
                contact.role or "Relevant Opportunities", contact.company_name,
            )
            body = _strip_placeholders(str(data.get("body", "")).strip())
            if not _has_structure(body):
                body = _normalize_gemma_draft(body, draft, profile) if gemma_ollama else draft["body"]
            return {"subject": subject, "body": _finalize_body(body, profile)}
        except Exception as exc:
            logger.warning("AI draft generation failed with model %s; using structured fallback: %s", settings.ai_model, exc)
            # Fallback to template if AI fails
            return self._get_fallback_draft(contact, resume_filename, mode)

    def generate_for_job(self, contact, job, match=None, resume_filename="resume.pdf") -> dict:
        profile = self._profile()
        draft = _structured_draft(contact, profile, "application", job=job)

        # Sanitize user-controlled inputs to prevent prompt injection
        safe_description = sanitize_input(job.description or "", max_len=10000)
        safe_company_context = sanitize_input(contact.company_context or "", max_len=5000)

        verified_job = {
            "company": job.company_name or contact.company_name,
            "title": job.title,
            "location": job.location or "",
            "official_url": job.url,
            "source": job.source,
            "source_url": job.source_url or job.url,
            "active": bool(job.active),
            "description_excerpt": safe_description[:1500],
            "skill_match": match or {},
        }
        target = {
            "structured_draft": draft,
            "recipient_name": contact.hr_name or "Hiring Team",
            "recipient_email": contact.email,
            "verified_job": verified_job,
            "sender_profile": profile,
            "resume_filename": resume_filename,
        }
        try:
            raw, gemma_ollama = self._complete(JOB_SYSTEM_PROMPT, target)
            data = _parse_ai_response(raw)
            subject = _subject_or_fallback(
                data.get("subject"), draft["subject"], job.title, job.company_name or contact.company_name,
            )
            body = _strip_placeholders(str(data.get("body", "")).strip())
            if not _has_structure(body):
                body = _normalize_gemma_draft(body, draft, profile) if gemma_ollama else draft["body"]
            if job.url and job.url not in body:
                body = draft["body"]
            return {"subject": subject, "body": _finalize_body(body, profile)}
        except Exception as exc:
            logger.warning("AI job email generation failed with model %s; using structured fallback: %s", settings.ai_model, exc)
            # Fallback to template if AI fails
            return {"subject": draft["subject"], "body": _finalize_body(draft["body"], profile)}
