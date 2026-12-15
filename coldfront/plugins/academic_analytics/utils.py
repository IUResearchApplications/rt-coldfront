import logging

import oracledb
import requests
from django.conf import settings

from coldfront.core.project.models import Project
from coldfront.core.publication.models import Publication, PublicationSource

logger = logging.getLogger(__name__)

REQUIRED_PUBLICATION_FIELDS = ("title", "author", "year", "journal", "unique_id")


def get_users(usernames: list[str]) -> list[tuple[str, str]]:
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


def format_author(author: str) -> str:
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


def format_journal(journal: str) -> str:
    """
    Removes the extra section [######] from the journal's title.
    """
    if not journal:
        return ""

    return journal.split("[")[0].strip()


def get_publications(usernames: list[str]) -> list[dict]:
    """
    Finds all publications a list of usernames have within the academic analytics database.
    """
    users = get_users(usernames)

    headers = {"apikey": settings.ACADEMIC_ANALYTICS_API_KEY}
    api_base = settings.ACADEMIC_ANALYTICS_API_BASE_ADDRESS.removesuffix("/")
    timeout = settings.ACADEMIC_ANALYTICS_API_TIMEOUT
    publications = []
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

        try:
            articles_result = requests.get(url=f"{api_base}/{person_id}/articles", headers=headers, timeout=timeout)
            articles_result.raise_for_status()
            articles = articles_result.json()
        except Exception:
            logger.error(f"Failed to fetch user {username}'s articles")
            continue

        for article in articles:
            duplicate = False
            for publication in publications:
                if article.get("DOI") == publication.get("unique_id"):
                    duplicate = True
                    break

            if not duplicate:
                publications.append(
                    {
                        "title": article.get("ArticleTitle"),
                        "author": format_author(article.get("Authors")),
                        "year": article.get("ArticleYear"),
                        "journal": format_journal(article.get("JournalName")),
                        "unique_id": article.get("DOI"),
                    }
                )

        try:
            proceedings_result = requests.get(
                url=f"{api_base}/{person_id}/proceedings", headers=headers, timeout=timeout
            )
            proceedings_result.raise_for_status()
            proceedings = proceedings_result.json()
        except Exception:
            logger.error(f"Failed to fetch user {username}'s proceedings")
            continue

        for proceeding in proceedings:
            duplicate = False
            for publication in publications:
                if proceeding.get("DOI") == publication.get("unique_id"):
                    duplicate = True
                    break

            if not duplicate:
                publications.append(
                    {
                        "title": proceeding.get("ProceedingTitle"),
                        "author": format_author(proceeding.get("Authors")),
                        "year": proceeding.get("ArticleYear"),
                        "journal": format_journal(proceeding.get("JournalName")),
                        "unique_id": proceeding.get("DOI"),
                    }
                )

    return publications


def remove_existing_publications(project_obj: Project, publications: list[dict]) -> list[dict]:
    """
    Removes publications from the list that already exist.
    """
    filtered_publications = []
    existing_unique_ids = project_obj.publication_set.filter().values_list("unique_id", flat=True)
    for publication in publications:
        if publication.get("unique_id") not in existing_unique_ids:
            filtered_publications.append(publication)

    return filtered_publications


def remove_publications_missing_data(publications: list[dict]) -> list[dict]:
    """
    Removes publications that are missing any required form data.
    """
    return [
        publication
        for publication in publications
        if all(publication.get(field) for field in REQUIRED_PUBLICATION_FIELDS)
    ]


def add_publication(project_obj: Project, publication: dict) -> None:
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
