"""Semantic matching with lazily loaded embeddings stored in the database."""
import logging
import math
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select, func

from app.db.models import JobEmbedding, JobPosting, Resume, ResumeEmbedding, StudentProfile
from app.db.session import SessionLocal
from app.services.resume_parser import parse_resume

logger = logging.getLogger(__name__)

# Embedding model configuration
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"  # 384 dimensions
_transformer_available = None


class SemanticMatcher:
    """Semantic matching using vector embeddings."""

    def __init__(self):
        self._model = None
        self._model_name = EMBEDDING_MODEL

    def _get_model(self) -> Optional["SentenceTransformer"]:
        """Lazy load the embedding model."""
        global _transformer_available
        if _transformer_available is False:
            return None

        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
                _transformer_available = True
                self._model = SentenceTransformer(self._model_name)
                logger.info(f"Loaded embedding model: {self._model_name}")
            except ImportError:
                _transformer_available = False
                logger.warning("sentence-transformers is unavailable; semantic matching is disabled")
                return None
            except Exception as e:
                logger.error(f"Failed to load embedding model: {e}")
                return None
        return self._model

    def generate_embedding(self, text: str) -> Optional[list[float]]:
        """Generate embedding for text."""
        model = self._get_model()
        if model is None:
            return None

        try:
            embedding = model.encode(text, normalize_embeddings=True)
            return embedding.tolist()
        except Exception as e:
            logger.error(f"Failed to generate embedding: {e}")
            return None

    def store_job_embedding(self, job_id: int, text: str) -> bool:
        """Generate and store embedding for a job posting."""
        embedding = self.generate_embedding(text)
        if embedding is None:
            return False

        try:
            with SessionLocal() as db:
                # Upsert embedding
                existing = db.get(JobEmbedding, job_id)
                if existing:
                    existing.embedding = embedding
                    existing.model_name = self._model_name
                    existing.updated_at = datetime.now(timezone.utc)
                else:
                    db.add(JobEmbedding(
                        job_id=job_id,
                        embedding=embedding,
                        model_name=self._model_name
                    ))
                db.commit()
            return True
        except Exception as e:
            logger.error(f"Failed to store job embedding: {e}")
            return False

    def store_resume_embedding(self, user_id: int, text: str) -> bool:
        """Generate and store embedding for a user's resume/profile."""
        embedding = self.generate_embedding(text)
        if embedding is None:
            return False

        try:
            with SessionLocal() as db:
                existing = db.get(ResumeEmbedding, user_id)
                if existing:
                    existing.embedding = embedding
                    existing.model_name = self._model_name
                    existing.source_text = text[:5000]  # Store truncated source
                    existing.updated_at = datetime.now(timezone.utc)
                else:
                    db.add(ResumeEmbedding(
                        user_id=user_id,
                        embedding=embedding,
                        model_name=self._model_name,
                        source_text=text[:5000]
                    ))
                db.commit()
            return True
        except Exception as e:
            logger.error(f"Failed to store resume embedding: {e}")
            return False

    def _cosine_similarity(self, a: list[float], b: list[float]) -> float:
        """Compute cosine similarity between two vectors."""
        denominator = math.sqrt(sum(value * value for value in a) * sum(value * value for value in b))
        return sum(left * right for left, right in zip(a, b)) / denominator if denominator else 0.0

    def match_jobs_for_user(self, user_id: int, limit: int = 50, min_similarity: float = 0.3) -> list[dict]:
        """
        Find jobs matching user's resume using semantic similarity.
        Returns list of jobs with similarity scores.
        """
        limit = max(1, min(int(limit), 100))
        min_similarity = max(0.0, min(float(min_similarity), 1.0))
        # Get user's resume embedding
        with SessionLocal() as db:
            resume_embedding = db.get(ResumeEmbedding, user_id)
        if not resume_embedding or not resume_embedding.embedding:
            self.rebuild_resume_embedding(user_id)
            with SessionLocal() as db:
                resume_embedding = db.get(ResumeEmbedding, user_id)
            if not resume_embedding or not resume_embedding.embedding:
                return []

            # Get all job embeddings owned by this user
            job_embeddings = db.execute(
                select(JobEmbedding, JobPosting)
                .join(JobPosting, JobEmbedding.job_id == JobPosting.id)
                .where(JobPosting.active == True, JobPosting.owner_id == int(user_id))
            ).all()

        if not job_embeddings:
            return []

        results = []

        for job_emb, job in job_embeddings:
            if not job_emb.embedding:
                continue

            similarity = self._cosine_similarity(resume_embedding.embedding, job_emb.embedding)

            if similarity >= min_similarity:
                results.append({
                    "job_id": job.id,
                    "job": {
                        "id": job.id,
                        "title": job.title,
                        "company_name": job.company_name,
                        "location": job.location,
                        "description": job.description,
                        "url": job.url,
                        "source": job.source,
                        "match_score": job.match_score,
                        "match_reasons": job.match_reasons,
                        "evidence": job.evidence,
                        "active": job.active,
                        "verified_at": job.verified_at.isoformat() if job.verified_at else None,
                        "created_at": job.created_at.isoformat() if job.created_at else None,
                        "posted_at": job.posted_at.isoformat() if job.posted_at else None,
                        "contact_id": job.contact_id,
                        "salary_min": job.salary_min,
                        "salary_max": job.salary_max,
                        "salary_currency": job.salary_currency,
                        "experience_level": job.experience_level,
                    },
                    "semantic_score": round(similarity * 100, 1),
                })

        # Sort by semantic similarity descending
        results.sort(key=lambda x: x["semantic_score"], reverse=True)
        return results[:limit]

    def rebuild_resume_embedding(self, user_id: int) -> bool:
        """Build the candidate embedding from the saved profile and parsed resume."""
        with SessionLocal() as db:
            profile = db.get(StudentProfile, int(user_id))
            resume = db.scalar(select(Resume).where(Resume.user_id == int(user_id)))
            values = [
                getattr(profile, field, "") if profile else ""
                for field in ("full_name", "summary", "skills", "target_roles", "location")
            ]
            if resume and resume.content:
                try:
                    values.append(parse_resume(resume.content).raw_text)
                except Exception:
                    logger.info("Could not extract resume text for semantic matching", exc_info=True)
        text = "\n".join(str(value).strip() for value in values if value and str(value).strip())
        return self.store_resume_embedding(user_id, text) if text else False

    def find_similar_jobs(self, job_id: int, limit: int = 10, owner_id: int | None = None) -> list[dict]:
        """Find jobs similar to a given job using embeddings."""
        limit = max(1, min(int(limit), 100))
        with SessionLocal() as db:
            conditions = [JobEmbedding.job_id == int(job_id)]
            if owner_id is not None:
                conditions.append(JobPosting.owner_id == int(owner_id))
            job_emb = db.scalar(
                select(JobEmbedding).join(JobPosting, JobEmbedding.job_id == JobPosting.id).where(*conditions)
            )
            if not job_emb or not job_emb.embedding:
                return []

            # Get all job embeddings owned by this user
            conditions = [JobPosting.id != job_id, JobPosting.active == True]
            if owner_id is not None:
                conditions.append(JobPosting.owner_id == int(owner_id))

            job_embeddings = db.execute(
                select(JobEmbedding, JobPosting)
                .join(JobPosting, JobEmbedding.job_id == JobPosting.id)
                .where(*conditions)
            ).all()

        if not job_embeddings:
            return []

        results = []

        for other_emb, job in job_embeddings:
            if not other_emb.embedding:
                continue

            similarity = self._cosine_similarity(job_emb.embedding, other_emb.embedding)
            if similarity > 0.5:  # Only return reasonably similar jobs
                results.append({
                    "job_id": job.id,
                    "title": job.title,
                    "company_name": job.company_name,
                    "location": job.location,
                    "semantic_score": round(similarity * 100, 1),
                })

        results.sort(key=lambda x: x["semantic_score"], reverse=True)
        return results[:limit]

    def rebuild_all_embeddings(self, batch_size: int = 100, owner_id: int | None = None) -> dict:
        """Rebuild all job embeddings from job descriptions."""
        with SessionLocal() as db:
            conditions = [JobPosting.active == True]
            if owner_id is not None:
                conditions.append(JobPosting.owner_id == int(owner_id))
            total_jobs = db.scalar(select(func.count(JobPosting.id)).where(*conditions))
            jobs = db.scalars(
                select(JobPosting).where(*conditions)
            ).all()

        processed = 0
        failed = 0

        for job in jobs:
            # Combine title, description, and company for rich context
            text = f"{job.title}. {job.description or ''}. Company: {job.company_name}. Location: {job.location or 'Remote'}."
            if self.store_job_embedding(job.id, text):
                processed += 1
            else:
                failed += 1

            if (processed + failed) % batch_size == 0:
                logger.info(f"Embedding progress: {processed + failed}/{total_jobs}")

        resume_processed = self.rebuild_resume_embedding(owner_id) if owner_id is not None else False

        return {"total": total_jobs, "processed": processed, "failed": failed, "resume_processed": resume_processed}


# Global instance
semantic_matcher = SemanticMatcher()


def get_semantic_matcher() -> SemanticMatcher:
    """Get the global semantic matcher instance."""
    return semantic_matcher
