"""Skill vocabulary and matching shared by resume and job-description parsing.

Matching is deterministic: a skill is reported only if its name (or an alias) appears in the
source text as a whole token sequence. Nothing is inferred, so every reported skill can be traced
back to the text it came from.
"""

from __future__ import annotations

import re

# canonical name -> aliases (lower case). Kept deliberately broad but conservative: no
# single-letter or highly ambiguous names ("C", "R", "Go" only via longer aliases).
SKILL_LEXICON: dict[str, tuple[str, ...]] = {
    # languages
    "Python": ("python",),
    "Java": ("java",),
    "JavaScript": ("javascript", "ecmascript"),
    "TypeScript": ("typescript",),
    "C++": ("c++", "cpp"),
    "C#": ("c#", "csharp"),
    "Go": ("golang", "go lang"),
    "Rust": ("rust",),
    "Kotlin": ("kotlin",),
    "Swift": ("swift",),
    "Ruby": ("ruby",),
    "PHP": ("php",),
    "Scala": ("scala",),
    "SQL": ("sql",),
    "Bash": ("bash", "shell scripting"),
    "Dart": ("dart",),
    # frontend
    "React": ("react", "react.js", "reactjs"),
    "Next.js": ("next.js", "nextjs"),
    "Angular": ("angular",),
    "Vue": ("vue", "vue.js", "vuejs"),
    "HTML": ("html", "html5"),
    "CSS": ("css", "css3"),
    "Tailwind CSS": ("tailwind", "tailwind css"),
    "Redux": ("redux",),
    "Flutter": ("flutter",),
    "React Native": ("react native",),
    # backend / frameworks
    "Node.js": ("node.js", "nodejs", "node js"),
    "Express": ("express.js", "expressjs"),
    "Django": ("django",),
    "Flask": ("flask",),
    "FastAPI": ("fastapi",),
    "Spring Boot": ("spring boot", "springboot"),
    "Laravel": ("laravel",),
    ".NET": (".net", "dotnet", "asp.net"),
    "GraphQL": ("graphql",),
    "REST APIs": ("rest api", "rest apis", "restful"),
    "gRPC": ("grpc",),
    "Microservices": ("microservices", "microservice"),
    # data
    "PostgreSQL": ("postgresql", "postgres"),
    "MySQL": ("mysql",),
    "MongoDB": ("mongodb", "mongo"),
    "Redis": ("redis",),
    "Elasticsearch": ("elasticsearch", "elastic search"),
    "Kafka": ("kafka",),
    "RabbitMQ": ("rabbitmq",),
    "Spark": ("apache spark", "pyspark", "spark"),
    "Airflow": ("airflow",),
    "Snowflake": ("snowflake",),
    "BigQuery": ("bigquery",),
    "Pandas": ("pandas",),
    "NumPy": ("numpy",),
    "Data Modeling": ("data modeling", "data modelling"),
    "ETL": ("etl", "elt"),
    # ML / AI
    "Machine Learning": ("machine learning",),
    "Deep Learning": ("deep learning",),
    "PyTorch": ("pytorch",),
    "TensorFlow": ("tensorflow",),
    "scikit-learn": ("scikit-learn", "sklearn"),
    "NLP": ("nlp", "natural language processing"),
    "LLMs": ("llm", "llms", "large language models"),
    "Computer Vision": ("computer vision",),
    # cloud / devops
    "AWS": ("aws", "amazon web services"),
    "Azure": ("azure",),
    "GCP": ("gcp", "google cloud"),
    "Docker": ("docker",),
    "Kubernetes": ("kubernetes", "k8s"),
    "Terraform": ("terraform",),
    "CI/CD": ("ci/cd", "continuous integration", "continuous delivery"),
    "Jenkins": ("jenkins",),
    "GitHub Actions": ("github actions",),
    "Git": ("git",),
    "Linux": ("linux",),
    "Nginx": ("nginx",),
    "Observability": ("observability", "prometheus", "grafana", "opentelemetry"),
    # practices
    "System Design": ("system design", "distributed systems"),
    "Unit Testing": ("unit testing", "unit tests", "pytest", "jest", "junit"),
    "Agile": ("agile", "scrum", "kanban"),
    "Security": ("application security", "owasp", "security"),
    "Performance Optimization": ("performance optimization", "performance tuning"),
    "Data Structures": ("data structures",),
    "Algorithms": ("algorithms",),
    # non-technical
    "Stakeholder Management": ("stakeholder management", "stakeholders"),
    "Project Management": ("project management",),
    "Product Management": ("product management", "product roadmap"),
    "Leadership": ("leadership", "team lead", "led a team", "mentoring", "mentored"),
    "Communication": ("communication skills", "communication"),
    "Excel": ("microsoft excel", "ms excel", "spreadsheets"),
    "Figma": ("figma",),
}


def _pattern(alias: str) -> re.Pattern[str]:
    # Token boundaries that also work for names ending in symbols (C++, C#, .NET, CI/CD).
    return re.compile(r"(?<![\w+#.])" + re.escape(alias) + r"(?![\w+#])", re.IGNORECASE)


_COMPILED: list[tuple[str, list[re.Pattern[str]]]] = [
    (name, [_pattern(a) for a in aliases]) for name, aliases in SKILL_LEXICON.items()
]


def find_skills(text: str) -> list[str]:
    """Return canonical skill names found in ``text``, in order of first appearance."""
    if not text:
        return []
    hits: list[tuple[int, str]] = []
    for name, patterns in _COMPILED:
        positions = [m.start() for p in patterns if (m := p.search(text))]
        if positions:
            hits.append((min(positions), name))
    return [name for _, name in sorted(hits)]


def normalize_skill(name: str) -> str:
    """Map a free-text skill to its canonical lexicon name when it is a known alias."""
    cleaned = " ".join(name.strip().split())
    lowered = cleaned.lower()
    for canonical, aliases in SKILL_LEXICON.items():
        if lowered == canonical.lower() or lowered in aliases:
            return canonical
    return cleaned


def skill_key(name: str) -> str:
    """Stable key for de-duplicating skills."""
    return re.sub(r"[^a-z0-9+#.]+", "-", normalize_skill(name).lower()).strip("-")[:80]


def appears_in(text: str, phrase: str) -> bool:
    """True if ``phrase`` (or its known aliases) appears in ``text``; used as a grounding guard."""
    if not phrase.strip():
        return False
    canonical = normalize_skill(phrase)
    aliases = {phrase.strip().lower(), canonical.lower(), *SKILL_LEXICON.get(canonical, ())}
    return any(_pattern(a).search(text) for a in aliases if a)
