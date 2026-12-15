import logging
from typing import TypedDict

import oracledb
import requests
from django.conf import settings

from coldfront.core.project.models import Project
from coldfront.core.publication.models import Publication, PublicationSource

logger = logging.getLogger(__name__)

REQUIRED_PUBLICATION_FIELDS: tuple[str, ...] = ("title", "author", "year", "journal", "unique_id")


class PublicationData(TypedDict, total=False):
    """Shape of a publication as collected from the Academic Analytics API."""

    title: str | None
    author: str | None
    year: int | None
    journal: str | None
    unique_id: str | None


class CleanedPublicationData(TypedDict):
    """Shape of form.cleaned_data for a validated PublicationForm."""

    title: str
    author: str
    year: int
    journal: str
    unique_id: str | None
    add: bool


def get_users(usernames: list[str]) -> list[tuple[str, str | int]]:
    """
    Connects to an oracle database to grab users' IDs.

    ORACLE_DB_QUERY must select the username as the first column and the user's
    ID as the second; results are returned as (username, user_id) pairs.
    """
    oracledb.init_oracle_client()
    with oracledb.connect(
        user=settings.ORACLE_DB_USER, password=settings.ORACLE_DB_PASSWORD, dsn=settings.ORACLE_DB_DSN
    ) as connection:
        with connection.cursor() as cursor:
            results = cursor.execute(
                settings.ORACLE_DB_QUERY.format(
                    "'" + "','".join(username.replace("'", "''") for username in usernames) + "'"
                )
            ).fetchall()
            users = [(row[0], row[1]) for row in results]

    return users


def format_author(author: str | None) -> str:
    """
    Reformats the authors to "firstname lastname and firstname lastname and ..."
    """
    if not author:
        return ""
    formatted_authors = []
    for author in author.split("|"):
        author_split = author.split(",")
        if len(author_split) == 1:
            formatted_authors.append(author_split[0].strip())
        else:
            formatted_authors.append(f"{author_split[1].strip()} {author_split[0].strip()}")

    return " and ".join(formatted_authors)


def format_journal(journal: str | None) -> str:
    """
    Removes the extra section [######] from the journal's title.
    """
    if not journal:
        return ""

    return journal.split("[")[0].strip()


def get_publication_sub_types(
    api_base: str,
    sub_type: str,
    title_key: str,
    publications: list[PublicationData],
    username: str,
    person_id: str | int,
    headers: dict[str, str],
    timeout: int,
) -> list[PublicationData]:
    try:
        results = requests.get(url=f"{api_base}/{person_id}/{sub_type}", headers=headers, timeout=timeout)
        results.raise_for_status()
        results = results.json()
    except Exception:
        logger.error(f"Failed to fetch user {username}'s {sub_type}")
        return publications

    seen = {p.get("unique_id") for p in publications}
    for entry in results:
        doi = entry.get("DOI")
        if doi not in seen:
            seen.add(doi)
            publications.append(
                {
                    "title": entry.get(title_key),
                    "author": format_author(entry.get("Authors")),
                    "year": entry.get("ArticleYear"),
                    "journal": format_journal(entry.get("JournalName")),
                    "unique_id": entry.get("DOI"),
                }
            )

    return publications


def get_publications(usernames: list[str]) -> list[PublicationData]:
    """
    Finds all publications a list of usernames have within the academic analytics database.
    """
    users = get_users(usernames)

    headers = {"apikey": settings.ACADEMIC_ANALYTICS_API_KEY}
    api_base = settings.ACADEMIC_ANALYTICS_API_BASE_ADDRESS.removesuffix("/")
    timeout = settings.ACADEMIC_ANALYTICS_API_TIMEOUT
    publications: list[PublicationData] = []
    for username, user_id in users:
        client_faculty_id = eval(settings.ACADEMIC_ANALYTICS_FORMULA.format(int(user_id)), {"__builtins__": {}}, {})
        try:
            person_results = requests.get(
                url=f"{api_base}/GetPersonIdByClientFacultyId?clientFacultyId={client_faculty_id}",
                headers=headers,
                timeout=timeout,
            )
            person_results.raise_for_status()
            person_id = person_results.json().get("PersonId")
        except Exception:
            logger.error(f"Failed to fetch user {username}")
            continue

        if not person_id:
            continue

        publications = get_publication_sub_types(
            api_base, "articles", "ArticleTitle", publications, username, person_id, headers, timeout
        )

        publications = get_publication_sub_types(
            api_base, "proceedings", "ProceedingTitle", publications, username, person_id, headers, timeout
        )

    return publications


def remove_existing_publications(project_obj: Project, publications: list[PublicationData]) -> list[PublicationData]:
    """
    Removes publications from the list that already exist.
    """
    filtered_publications: list[PublicationData] = []
    existing_unique_ids = set(project_obj.publication_set.values_list("unique_id", flat=True))
    for publication in publications:
        if publication.get("unique_id") not in existing_unique_ids:
            filtered_publications.append(publication)

    return filtered_publications


def remove_publications_missing_data(publications: list[PublicationData]) -> list[PublicationData]:
    """
    Removes publications that are missing any required form data.
    """
    return [
        publication
        for publication in publications
        if all(publication.get(field) for field in REQUIRED_PUBLICATION_FIELDS)
    ]


def add_publication(project_obj: Project, publication: CleanedPublicationData) -> None:
    """
    Creates a new publication for the provided project.
    """
    Publication.objects.create(
        project=project_obj,
        title=publication["title"][:1024],
        author=publication["author"][:1024],
        year=publication["year"],
        journal=publication["journal"][:1024],
        unique_id=publication.get("unique_id"),
        source=PublicationSource.objects.get(name="aa"),
    )
