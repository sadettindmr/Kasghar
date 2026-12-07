"""Kayıtlı arama kaynakları. Yeni kaynak eklemek için listeye ekleyin."""

from sources.base import Field, SearchQuery, Source
from sources.crossref import CrossrefSource
from sources.pubmed import PubMedSource
from sources.openalex import OpenAlexSource
from sources.europepmc import EuropePMCSource
from sources.scopus import ScopusSource
from sources.semanticscholar import SemanticScholarSource
from sources.core_ac import CORESource
from sources.clinicaltrials import ClinicalTrialsSource
from sources.doaj import DOAJSource
from sources.datacite import DataCiteSource
from sources.opencitations import OpenCitationsSource
from sources.imported import ImportedSource

SOURCES: dict[str, Source] = {s.id: s for s in [
    CrossrefSource(),
    PubMedSource(),
    OpenAlexSource(),
    EuropePMCSource(),
    ScopusSource(),
    SemanticScholarSource(),
    CORESource(),
    ClinicalTrialsSource(),
    DOAJSource(),
    DataCiteSource(),
    OpenCitationsSource(),
    ImportedSource(),
]}

__all__ = ["SOURCES", "Field", "SearchQuery", "Source"]
