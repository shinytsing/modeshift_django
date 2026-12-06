from django.core.management import BaseCommand, call_command

from apps.tools.models import FoodItem


class Command(BaseCommand):
    help = "在食物库为空时初始化完整食物数据"

    def handle(self, *args, **options):
        count = FoodItem.objects.count()
        if count:
            self.stdout.write(f"食物库已有 {count} 条数据，跳过初始化")
            return

        call_command("init_accurate_food_data_v3")
        call_command("add_complete_food_nutrition")
        self.stdout.write(self.style.SUCCESS(f"食物库初始化完成，共 {FoodItem.objects.count()} 条数据"))
