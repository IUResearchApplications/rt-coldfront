import logging
from typing import Any, cast

from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.forms import formset_factory
from django.forms.formsets import BaseFormSet
from django.http import HttpRequest
from django.http.response import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.views.generic.base import TemplateView

from coldfront.core.project.models import Project
from coldfront.plugins.academic_analytics.forms import PublicationForm
from coldfront.plugins.academic_analytics.utils import (
    CleanedPublicationData,
    PublicationData,
    add_publication,
    get_publications,
    remove_existing_publications,
    remove_publications_missing_data,
)

logger = logging.getLogger(__name__)


class AcademicAnalyticsPublications(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = "academic_analytics/publications.html"

    def test_func(self) -> bool:
        project_pk = self.request.GET.get("project_pk")
        if not project_pk:
            project_pk = self.request.POST.get("project_pk")
        project_obj = get_object_or_404(Project, pk=project_pk)
        if self.request.user.is_superuser:
            return True

        if project_obj.pi == self.request.user:
            return True

        if project_obj.projectuser_set.filter(
            user=self.request.user, role__name="Manager", status__name="Active"
        ).exists():
            return True

        return False

    def get_publication_data(self, project_obj: Project) -> list[PublicationData]:
        usernames = project_obj.projectuser_set.filter(status__name="Active").values_list("user__username", flat=True)
        publication_data = get_publications(list(usernames))
        publication_data = remove_existing_publications(project_obj, publication_data)
        publication_data = remove_publications_missing_data(publication_data)
        return publication_data

    def create_publication_formset(
        self, publication_data: list[PublicationData], data: dict | None = None
    ) -> BaseFormSet | list:
        if not publication_data:
            return []

        publication_formset = formset_factory(PublicationForm, max_num=len(publication_data))
        publication_formset = publication_formset(data, initial=publication_data, prefix="publicationform")
        return publication_formset

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        project_obj = get_object_or_404(Project, pk=request.GET.get("project_pk"))

        context: dict[str, Any] = {}
        context["project_pk"] = request.GET.get("project_pk")
        context["publication_formset"] = self.create_publication_formset(self.get_publication_data(project_obj))

        return render(request, self.template_name, context)

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        project_obj = get_object_or_404(Project, pk=request.POST.get("project_pk"))

        context: dict[str, Any] = {}
        context["project_pk"] = request.POST.get("project_pk")
        publication_data = self.get_publication_data(project_obj)
        publication_formset = self.create_publication_formset(publication_data, request.POST)
        num_added_pubs = 0
        if publication_formset:
            if publication_formset.is_valid():
                for form in publication_formset:
                    data = form.cleaned_data
                    if data.get("add"):
                        add_publication(project_obj, cast(CleanedPublicationData, data))
                        num_added_pubs += 1
            else:
                logger.error(
                    f"Error adding publications to project (project pk={project_obj.pk})."
                    f"Errors: {publication_formset.errors}"
                )
                raise Exception("Error adding publications")

        if num_added_pubs:
            logger.info(f"{num_added_pubs} aa publications were added to a project with id {project_obj.pk}")

        publication_data = remove_existing_publications(project_obj, publication_data)
        context["publication_formset"] = self.create_publication_formset(publication_data)

        return render(request, self.template_name, context)
