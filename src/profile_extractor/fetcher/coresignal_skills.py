"""Rank CoreSignal skills using explicit mentions in the filtered profile."""

import re
from collections import defaultdict

from profile_extractor.models import Profile

# Each line starts with the display name, followed by equivalent spellings.
_TERMS = """
Python|Python (programming language)
JavaScript|JS
TypeScript
SQL
Java
C|C (programming language)
R|R (programming language)
C++|C++ (programming language)
C#
.NET
.NET Framework
ASP.NET
Git
GitHub
HTML
CSS
Tailwind CSS
React|React.js|ReactJS
Angular
Node.js|NodeJS
Vue.js|VueJS
Django
Flask
FastAPI
Spring Boot
PHP
Kotlin
Swift
Rust
Golang
Linux
Bash
PostgreSQL|Postgres
MySQL
Microsoft SQL Server|SQL Server
MongoDB
Redis
Oracle Database
AWS|Amazon Web Services
Azure|Microsoft Azure
Google Cloud|Google Cloud Platform|GCP
Docker
Kubernetes|K8s
Terraform
Jenkins
CI/CD
DevOps
REST APIs|REST API
GraphQL
Microservices
Power BI|Microsoft Power BI|PowerBI
Tableau
Microsoft Excel|Excel
Microsoft PowerPoint|PowerPoint
Microsoft Office
Jira
Figma
Pandas
NumPy
Scikit-learn|sklearn
TensorFlow
PyTorch
Spark|Apache Spark
Hadoop
Kafka|Apache Kafka
Snowflake
Databricks
LangChain
LLMs|LLM|large language model|large language models
NLP|natural language processing
Machine Learning|ML
Deep Learning
Generative AI|GenAI
Artificial Intelligence|AI|AI (artificial intelligence)
Data Analysis
Data Analytics
Data Science
Data Visualization|Data Visualisation
Data Engineering
Data Structures
Algorithms
A/B Testing
Product Management
Project Management
Agile Methodologies
Scrum
Software Engineering
Software Development
Web Development
Full-stack Development|Full Stack Development
Front-end Development|Frontend Development
Back-end Development|Backend Development
Object-oriented Programming|OOP|object-oriented programming (oop)
Quality Assurance
Quality Management
Business Analysis
Market Research
Financial Analysis
Digital Marketing
SEO|Search Engine Optimization
Stakeholder Management
Risk Management
Team Leadership
Leadership
Communication
Teamwork
Problem Solving|Problem-solving
Critical Thinking
Data Cleaning
Data Collection
Data Annotation
Data Modeling|Data Modelling
Data Pipelines
Change Data Capture|Change Data Capture (CDC)
DAX
Blockchain
RAG|Retrieval-Augmented Generation|Retrieval Augmented Generation
Content Creation
Catalog Management|Catalogue Management
Classroom Management
Community Engagement
Cross-functional Collaboration
Customer Engagement
Accessibility Compliance
Session Management
Quality Control
Customer Service
Sales Management
Business Development
Recruitment
Financial Modeling|Financial Modelling
Copywriting
Negotiation
Strategic Planning
Process Improvement
Public Speaking
Time Management
"""
_NAMES = {}
for line in _TERMS.strip().splitlines():
    canonical, *aliases = line.split("|")
    for term in (canonical, *aliases):
        _NAMES[term.casefold()] = canonical

# Longest first so SQL Server, for example, is a single match.
_PATTERN = re.compile(
    r"(?<![\w+#])(?:"
    + "|".join(re.escape(k) for k in sorted(_NAMES, key=len, reverse=True))
    + r")(?![\w+#])",
    re.I,
)
_GENERIC = {
    "across",
    "access",
    "actionable insights",
    "acquiring",
    "led",
    "managing",
    "teams",
    "data",
    "stack",
    "processes",
    "technical skills",
    "development",
}
_ROLE = re.compile(r"(?:^| )(developer|engineer|analyst|manager|intern|specialist|consultant)$")


def _normalize(values: list[str] | None, *, inferred: bool = False) -> list[str]:
    unique = {}
    for value in values or []:
        clean = " ".join(value.split()).rstrip(".")
        key = clean.casefold()
        if not key or (inferred and (key in _GENERIC or _ROLE.search(key))):
            continue
        name = _NAMES.get(key, clean)
        unique.setdefault(name.casefold(), name)
    return list(unique.values())


def _recency(dates: str | None) -> int:
    if not dates:
        return 0
    if dates.casefold().endswith("present"):
        return 10000
    years = re.findall(r"\b(?:19|20)\d{2}\b", dates)
    return int(years[-1]) if years else 0


def enrich_skills(profile: Profile) -> None:
    """Keep historical and inferred data separate from demonstrated skills."""
    listed = _normalize(profile.listed_skills if profile.skills_description else profile.skills)
    inferred = _normalize(profile.inferred_skills, inferred=True)
    history = _normalize(profile.historical_skills)
    profile.listed_skills = listed or None
    profile.inferred_skills = inferred or None
    profile.historical_skills = history or None
    names = {s.casefold(): s for s in history + inferred + listed}
    sources = defaultdict(list)
    latest = defaultdict(int)
    strong = set()

    def add(skill: str, section: str, dates: str | None = None, direct: bool = True):
        name = names.setdefault(skill.casefold(), skill)
        if section not in sources[name]:
            sources[name].append(section)
        if direct:
            strong.add(name)
        latest[name] = max(latest[name], _recency(dates))

    def scan(section, text, dates=None, direct=True):
        if not text:
            return
        text = " ".join(text.split())
        for match in _PATTERN.finditer(text):
            token = match.group()
            if token.casefold() in {"c", "r"} and (
                not token.isupper() or token.lower() not in names
            ):
                continue
            if (
                token.casefold() in {"excel", "swift", "rust", "spark", "ml", "js", "rag"}
                and token.islower()
                and token not in names
            ):
                continue
            add(_NAMES[token.casefold()], section, dates, direct)

    for name in listed:
        add(name, "listed")
    for job in profile.experience or []:
        for name in _normalize((job.skills_preview or "").split(",")):
            add(name, "experience", job.dates)
        scan("experience", job.description, job.dates)
        scan("experience", job.title, job.dates, direct=False)
    for project in profile.projects or []:
        for name in _normalize(project.skills):
            add(name, "projects", project.dates)
        scan("projects", project.title, project.dates)
        scan("projects", project.description, project.dates)
    for cert in profile.certifications or []:
        scan("certifications", cert.name, cert.issue_date)
    for school in profile.education or []:
        for text in (school.description, school.field_of_study, school.degree):
            scan("education", text, school.dates, direct=False)
    scan("headline", profile.headline, direct=False)
    scan("experience", profile.job_title, direct=False)

    # Repeating a title in the same section is not independent confirmation.
    selected = [name for name, sections in sources.items() if name in strong or len(sections) > 1]

    listed_keys = {s.casefold() for s in listed}

    def rank(skill: str) -> tuple[int, int, int]:
        if skill.casefold() in listed_keys:
            return (0, 0, 0)
        return (1, -latest[skill], int(skill not in strong))

    selected.sort(key=rank)
    profile.skills = selected or None
    profile.skills_description = (
        "Skills identified from the candidate's profile, including experience, projects, "
        "education and certifications."
        if selected
        else None
    )
    profile.inferred_skills_description = (
        "Additional skills inferred by CoreSignal from the candidate's profile content."
        if inferred
        else None
    )
