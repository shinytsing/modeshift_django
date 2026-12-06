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

        fallback_nutrition = {
            "佛跳墙": (420, 28, 24, 20, 2, 3, 1100),
            "包子豆浆": (280, 10, 8, 42, 2, 6, 650),
            "华夫饼": (340, 8, 16, 42, 12, 14, 480),
            "小笼包": (260, 12, 9, 32, 2, 4, 700),
            "希腊沙拉": (180, 6, 12, 12, 4, 5, 420),
            "干煸豆角": (240, 8, 14, 22, 6, 5, 720),
            "意式烩饭": (360, 10, 12, 52, 2, 3, 680),
            "日式味增汤": (80, 5, 3, 8, 1, 2, 780),
            "泰式芒果糯米饭": (330, 5, 10, 55, 2, 24, 180),
            "清蒸鲈鱼": (220, 34, 8, 2, 0, 0, 520),
            "炸猪排": (420, 27, 25, 24, 2, 1, 780),
            "烤三文鱼": (360, 34, 23, 0, 0, 0, 420),
            "烧烤": (400, 28, 25, 12, 2, 3, 1050),
            "烧鹅": (430, 30, 31, 4, 0, 1, 720),
            "煎饼果子": (360, 12, 14, 45, 2, 4, 780),
            "燕麦粥": (220, 8, 6, 35, 5, 12, 120),
            "盖浇饭": (520, 20, 16, 68, 3, 4, 900),
            "红烧狮子头": (430, 24, 30, 12, 1, 4, 850),
            "红烧茄子": (260, 5, 18, 20, 6, 8, 720),
            "茶碗蒸": (150, 12, 9, 5, 0, 1, 480),
            "蒜蓉粉丝蒸扇贝": (240, 22, 7, 24, 1, 2, 760),
            "蚂蚁上树": (330, 14, 14, 38, 2, 3, 980),
            "韩式冷面": (360, 12, 6, 62, 3, 8, 980),
            "韩式煎饼": (300, 8, 14, 34, 3, 3, 760),
            "麻辣香锅": (460, 25, 30, 20, 5, 4, 1250),
        }
        fields = ("calories", "protein", "fat", "carbohydrates", "fiber", "sugar", "sodium")
        for name, values in fallback_nutrition.items():
            food = FoodItem.objects.filter(name=name, calories=0).first()
            if food:
                for field, value in zip(fields, values):
                    setattr(food, field, value)
                food.save(update_fields=list(fields))

        remaining = FoodItem.objects.filter(calories=0).count()
        if remaining:
            self.stderr.write(self.style.ERROR(f"仍有 {remaining} 条食物缺少营养数据"))
            raise RuntimeError("food nutrition initialization incomplete")
        self.stdout.write(self.style.SUCCESS(f"食物库初始化完成，共 {FoodItem.objects.count()} 条数据"))
