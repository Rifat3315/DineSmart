from django.core.management.base import BaseCommand
from core.models import Category, MenuItem, RestaurantTable


class Command(BaseCommand):
    help = "Seed DineSmart with demo categories, menu items, and tables"

    def handle(self, *args, **options):
        cats = {
            "Biryani": "biryani",
            "Kebab": "kebab",
            "Curry": "curry",
            "Drinks": "drinks",
            "Dessert": "dessert",
        }
        cat_objs = {}
        for i, (name, slug) in enumerate(cats.items()):
            obj, _ = Category.objects.get_or_create(
                slug=slug, defaults={"name": name, "display_order": i, "is_drink": slug == "drinks"}
            )
            cat_objs[name] = obj

        # Pictures come from frontend/static/img/menu/ (see MenuItem.display_image)
        items = [
            ("Kacchi Biryani", "Biryani", 350, "spicy"),
            ("Morog Polao", "Biryani", 280, "medium"),
            ("Chicken Kebab", "Kebab", 280, "medium"),
            ("Seekh Kebab", "Kebab", 220, "spicy"),
            ("Beef Rezala", "Curry", 420, "spicy"),
            ("Prawn Malaikari", "Curry", 450, "mild"),
            ("Borhani", "Drinks", 60, ""),
            ("Matha", "Drinks", 50, ""),
            ("Firni", "Dessert", 90, ""),
        ]
        for name, cat, price, spice in items:
            MenuItem.objects.get_or_create(
                name=name,
                defaults={
                    "category": cat_objs[cat],
                    "price": price,
                    "spice_level": spice,
                },
            )

        for label, capacity in [("Table #1", 2), ("Table #2", 4), ("Table #5", 4), ("Table #8", 6)]:
            RestaurantTable.objects.get_or_create(label=label, defaults={"capacity": capacity})

        self.stdout.write(self.style.SUCCESS(
            f"Seeded {MenuItem.objects.count()} menu items, "
            f"{Category.objects.count()} categories, "
            f"{RestaurantTable.objects.count()} tables."
        ))
