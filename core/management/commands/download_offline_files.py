import urllib.request

from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Saves Bootstrap and the home page photos in frontend/static/, so the site works without internet."

    def handle(self, *args, **options):
        folder = settings.STATICFILES_DIRS[0]
        for path, url in settings.ONLINE_FILES.items():
            target = folder / path
            if target.exists():
                self.stdout.write(f"Already saved: {path}")
                continue
            # Some photo sites refuse requests that don't look like a browser.
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    data = response.read()
            except OSError as error:
                self.stderr.write(f"Could not download {path}: {error}")
                continue
            if path.endswith((".css", ".js")):
                # The ".map" file these lines point to is not downloaded,
                # and collectstatic stops when it can't find it.
                lines = data.decode("utf-8").splitlines(keepends=True)
                data = "".join(line for line in lines if "sourceMappingURL=" not in line).encode("utf-8")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            self.stdout.write(self.style.SUCCESS(f"Saved: {path}"))
