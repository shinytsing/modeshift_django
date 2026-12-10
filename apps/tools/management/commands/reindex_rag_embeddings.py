from django.core.management.base import BaseCommand

from apps.tools.models.rag_models import RequirementChunk
from apps.tools.services.rag_service import embed


class Command(BaseCommand):
    help = "Rebuild all requirement RAG chunk vectors with the configured embedding service"

    def handle(self, *args, **options):
        chunks = list(RequirementChunk.objects.all().only("id", "content"))
        for chunk in chunks:
            chunk.vector = embed(chunk.content)
        RequirementChunk.objects.bulk_update(chunks, ["vector"]) if chunks else None
        self.stdout.write(self.style.SUCCESS(f"Reindexed {len(chunks)} RAG chunks"))
