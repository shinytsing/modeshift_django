"""造数据的工厂。

为什么用 factory_boy 而不是 create_user(phone=..., password=...)：
- 硬编码字段会在业务加了唯一约束 / 必填字段后集体炸掉，且炸在不相干用例上；
- 工厂把「怎么造一个合法用户」收敛到一处，模型变了只改这里。
"""

from __future__ import annotations

import itertools
import uuid

import factory
from django.contrib.auth import get_user_model

User = get_user_model()

_counter = itertools.count(1)


class UserFactory(factory.django.DjangoModelFactory):
    """造一个「注册流程走完」的用户。

    为什么必须补 UserRole / UserStatus：
    注册 API（views.py:1291-1293）会创建 UserRole/UserStatus/UserMembership，
    但 User.objects.create_user() 只触发 Profile 的 post_save signal，
    另外三个不会自动建。少建 UserRole 会让 admin_required 抛 DoesNotExist 直接跳转，
    用例会因为「造数不完整」假红，且很难查。

    参数（用法：UserFactory(role="admin", account_status="banned")）：
        role:  "user" | "admin"
        account_status: "active" | "suspended" | "banned" | "deleted"
        password: 明文密码，默认 Qafw!test123

    实现要点：这三个都用 post_generation 声明，不用普通类属性。
    普通类属性会被 factory_boy 当成模型字段传给 User(...)，直接 FieldError；
    而 post_generation 的参数由 factory_boy 消费，不落模型，且能通过 extracted 取到值。
    """

    class Meta:
        model = User
        django_get_or_create = ("username",)
        skip_postgeneration_save = True

    username = factory.Sequence(lambda n: f"qafw_user_{n}")
    email = factory.LazyFunction(lambda: f"qafw_{uuid.uuid4().hex[:10]}@example.com")
    is_active = True
    is_staff = False
    is_superuser = False

    @factory.post_generation
    def password(self, create, extracted, **kwargs):
        raw = extracted or "Qafw!test123"
        self.set_password(raw)
        if create:
            self.save(update_fields=["password"])

    @factory.post_generation
    def role(self, create, extracted, **kwargs):
        if not create:
            return
        from apps.users.models import UserRole

        UserRole.objects.update_or_create(user=self, defaults={"role": extracted or "user"})

    @factory.post_generation
    def account_status(self, create, extracted, **kwargs):
        if not create:
            return
        from apps.users.models import UserMembership, UserStatus

        UserStatus.objects.update_or_create(user=self, defaults={"status": extracted or "active"})
        UserMembership.objects.get_or_create(user=self, defaults={"membership_type": "free"})


class AdminUserFactory(UserFactory):
    """业务管理员：role=admin。

    注意不要用 is_superuser 来表达「管理员」——
    admin_required 只看 UserRole.role，superuser 反而进不去（缺陷 F6）。
    """

    username = factory.Sequence(lambda n: f"qafw_admin_{n}")

    @factory.post_generation
    def role(self, create, extracted, **kwargs):
        # 覆盖父类：不管调用方传什么，业务管理员恒为 role=admin
        if not create:
            return
        from apps.users.models import UserRole

        UserRole.objects.update_or_create(user=self, defaults={"role": "admin"})


class SuperUserFactory(UserFactory):
    """Django 原生超管：is_superuser=True，但没有 UserRole(admin)。

    专门用来复现「超管进不了业务后台」这个缺陷。
    """

    username = factory.Sequence(lambda n: f"qafw_su_{n}")
    is_staff = True
    is_superuser = True

    @factory.post_generation
    def role(self, create, extracted, **kwargs):
        # 刻意不建 UserRole —— 这正是要复现的现象：
        # is_superuser=True 但没有 UserRole，admin_required 会把超管挡在门外。
        return


class HomeworkSubmissionFactory(factory.django.DjangoModelFactory):
    """作业提交。file 字段用 ContentFile 造一个最小合法图片，不落真实磁盘。"""

    class Meta:
        model = "grading.HomeworkSubmission"

    user = factory.SubFactory(UserFactory)
    file = factory.django.FileField(filename="homework.png", data=b"\x89PNG\r\n\x1a\n")
    file_type = "image"
    status = "pending"
    task_id = factory.LazyFunction(lambda: str(uuid.uuid4()))


class GeneratedPaperFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "grading.GeneratedPaper"

    submission = factory.SubFactory(HomeworkSubmissionFactory)
    user = factory.SelfAttribute("submission.user")
    paper_data = factory.LazyFunction(lambda: {"questions": [], "title": "错题再练卷"})
    total_questions = 0


# --- tools 域：/tools/food_randomizer/ --------------------------------------
# 模型来源：apps/tools/models/legacy_models.py（FoodItem / Session / History /
# FoodPhotoBinding）与 nutrition_models.py（FoodNutrition / FoodRandomizationLog）。
# 这两套模型是不同表，pure-random 的 exclude_recent 把 FoodRandomizationLog.food_id
# （指向 FoodNutrition）拿去排除 FoodItem.id，属于跨表 ID 混用，见已知缺陷。


class FoodItemFactory(factory.django.DjangoModelFactory):
    """食物条目。所有营养字段都给合法数值，避免 _calculate_food_health_score 除零。"""

    class Meta:
        model = "tools.FoodItem"

    name = factory.Sequence(lambda n: f"qafw_food_{n}")
    description = "测试用食物"
    meal_types = factory.LazyFunction(lambda: ["lunch", "dinner"])
    cuisine = "chinese"
    difficulty = "easy"
    cooking_time = 20
    ingredients = factory.LazyFunction(lambda: ["测试食材"])
    tags = factory.LazyFunction(lambda: ["素食", "高蛋白"])
    image_url = ""
    calories = 500
    protein = 25.0
    fat = 10.0
    carbohydrates = 60.0
    fiber = 6.0
    sugar = 4.0
    sodium = 200.0
    is_active = True
    popularity_score = 0.0


class FoodRandomizationSessionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "tools.FoodRandomizationSession"

    user = factory.SubFactory(UserFactory)
    meal_type = "lunch"
    cuisine_preference = "mixed"
    status = "completed"
    selected_food = factory.SubFactory(FoodItemFactory)
    alternative_foods = factory.LazyFunction(list)


class FoodHistoryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "tools.FoodHistory"

    user = factory.SubFactory(UserFactory)
    session = factory.SubFactory(FoodRandomizationSessionFactory)
    food_item = factory.SubFactory(FoodItemFactory)
    meal_type = "lunch"
    rating = None
    feedback = ""
    was_cooked = False


class FoodNutritionFactory(factory.django.DjangoModelFactory):
    """FoodRandomizationLog.food 指向的模型（nutrition 域），与 FoodItem 不同表。"""

    class Meta:
        model = "tools.FoodNutrition"

    name = factory.Sequence(lambda n: f"qafw_nutrition_{n}")
    cuisine = "chinese"
    meal_type = "lunch"
    calories = 400


class FoodRandomizationLogFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "tools.FoodRandomizationLog"

    user = factory.SubFactory(UserFactory)
    food = factory.SubFactory(FoodNutritionFactory)
    session_id = factory.Sequence(lambda n: f"qafw_session_{n}")
    selected = True
