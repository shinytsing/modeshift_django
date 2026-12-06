# QAToolbox/apps/tools/views/food_randomizer_views.py
"""
食物随机器相关的视图函数
"""

import json
import logging
import random
from datetime import datetime, timedelta

from django.contrib.auth.decorators import login_required
from django.db import models
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from apps.tools.models import FoodRandomizationLog
from apps.tools.models.legacy_models import FoodHistory, FoodItem, FoodPhotoBinding, FoodRandomizationSession

logger = logging.getLogger(__name__)


def _calculate_food_health_score(food):
    """计算食物健康评分 - 更严格的评分标准"""
    score = 0  # 从0开始计算

    # 营养成分评分 (总分100分)
    if food.calories > 0:
        # 蛋白质评分 (0-25分)
        protein_ratio = (food.protein * 4) / food.calories * 100
        if protein_ratio >= 20:
            score += 25
        elif protein_ratio >= 15:
            score += 20
        elif protein_ratio >= 10:
            score += 15
        elif protein_ratio >= 5:
            score += 10
        else:
            score += 5

        # 脂肪评分 (0-20分) - 低脂食物得分更高
        fat_ratio = (food.fat * 9) / food.calories * 100
        if fat_ratio <= 15:
            score += 20
        elif fat_ratio <= 25:
            score += 15
        elif fat_ratio <= 35:
            score += 10
        elif fat_ratio <= 45:
            score += 5
        else:
            score += 0  # 高脂食物不得分

        # 碳水化合物评分 (0-15分)
        carb_ratio = (food.carbohydrates * 4) / food.calories * 100
        if 40 <= carb_ratio <= 60:
            score += 15
        elif 30 <= carb_ratio <= 70:
            score += 10
        elif 20 <= carb_ratio <= 80:
            score += 5
        else:
            score += 0

    # 膳食纤维评分 (0-15分)
    fiber_value = getattr(food, "fiber", 0) or getattr(food, "dietary_fiber", 0)
    if fiber_value >= 8:
        score += 15
    elif fiber_value >= 5:
        score += 12
    elif fiber_value >= 3:
        score += 8
    elif fiber_value >= 1:
        score += 5
    else:
        score += 0

    # 钠含量评分 (0-15分) - 低钠食物得分更高
    sodium_value = food.sodium if food.sodium > 0 else 500  # 如果钠为0，假设为500mg
    if sodium_value <= 150:
        score += 15
    elif sodium_value <= 300:
        score += 12
    elif sodium_value <= 500:
        score += 8
    elif sodium_value <= 800:
        score += 5
    else:
        score += 0  # 高钠食物不得分

    # 糖分评分 (0-10分) - 低糖食物得分更高
    sugar_value = food.sugar if food.sugar > 0 else 10  # 如果糖为0，假设为10g
    if sugar_value <= 3:
        score += 10
    elif sugar_value <= 6:
        score += 8
    elif sugar_value <= 10:
        score += 5
    elif sugar_value <= 15:
        score += 3
    else:
        score += 0  # 高糖食物不得分

    # 健康标签加分 (0-10分) - 减少加分
    health_bonus = 0
    tags = getattr(food, "tags", [])
    if isinstance(tags, list):
        if "素食" in tags:
            health_bonus += 1
        if "无麸质" in tags:
            health_bonus += 1
        if "低脂" in tags:
            health_bonus += 2
        if "高蛋白" in tags:
            health_bonus += 2
        if "低碳水" in tags:
            health_bonus += 2
        if "有机" in tags:
            health_bonus += 2

    score += min(health_bonus, 10)  # 最多加10分

    # 确保分数在0-100范围内
    return max(0, min(100, int(score)))


@csrf_exempt
@require_http_methods(["POST"])
def food_randomizer_pure_random_api(request):
    """食物随机器纯随机API - 使用数据库数据"""
    try:
        # 解析请求数据
        data = json.loads(request.body)
        cuisine_type = data.get("cuisine_type", "all")
        meal_type = data.get("meal_type", "all")
        exclude_recent = data.get("exclude_recent", True)

        # 从数据库获取活跃的食物数据 - 使用FoodItem模型
        queryset = FoodItem.objects.all()

        # 处理cuisine_type过滤
        if cuisine_type != "all" and cuisine_type != "mixed":
            queryset = queryset.filter(cuisine=cuisine_type)
        # 如果是'mixed'，则不过滤cuisine类型，显示所有菜系

        # 处理meal_type过滤
        # SQLite does not support JSONField ``contains`` lookups. Filter the
        # small food catalog in Python so the endpoint works on every backend.

        # 排除最近食用的食物（如果需要的话）
        if exclude_recent and request.user.is_authenticated:
            # 获取用户最近3天内食用过的食物
            recent_cutoff = datetime.now() - timedelta(days=3)
            recent_food_ids = FoodRandomizationLog.objects.filter(
                user=request.user, created_at__gte=recent_cutoff, selected=True
            ).values_list("food_id", flat=True)
            queryset = queryset.exclude(id__in=recent_food_ids)

        # 转换为列表
        available_foods = list(queryset)
        if meal_type in ["breakfast", "lunch", "dinner", "snack"]:
            available_foods = [food for food in available_foods if meal_type in (food.meal_types or [])]

        if not available_foods:
            return JsonResponse({"success": False, "error": "没有找到符合条件的食物"}, status=404)

        # 随机选择食物
        selected_food = random.choice(available_foods)

        # 生成推荐理由
        reasons = [
            "营养均衡，适合当前季节",
            "制作简单，适合忙碌的生活",
            "口感丰富，满足味蕾需求",
            "健康美味，符合现代饮食理念",
            "经典菜品，值得一试",
            "富含蛋白质，有助于肌肉健康",
            "低脂健康，适合减肥期间",
            "高纤维食物，促进消化",
            "维生素丰富，增强免疫力",
        ]

        # 获取备选食物（除了选中的食物）
        alternative_foods = [f for f in available_foods if f.id != selected_food.id]
        alternatives = random.sample(alternative_foods, min(3, len(alternative_foods)))

        # 将选中的食物转换为字典格式 - 适配FoodItem模型
        def food_to_dict(food):
            # 优先使用FoodItem.image_url，然后检查FoodPhotoBinding，最后使用默认图片
            import os
            from django.conf import settings
            from apps.tools.models.legacy_models import FoodPhotoBinding

            image_url = "/static/img/food/default-food.svg"  # 默认图片

            # 1. 首先检查FoodItem表中的image_url字段
            if food.image_url:
                # 检查图片文件是否存在
                if food.image_url.startswith("/media/"):
                    # 媒体文件路径
                    media_path = food.image_url.replace("/media/", "")
                    full_path = os.path.join(settings.MEDIA_ROOT, media_path)
                    if os.path.exists(full_path):
                        image_url = food.image_url
                elif food.image_url.startswith("/static/"):
                    # 静态文件路径
                    static_path = food.image_url.replace("/static/", "")
                    full_path = os.path.join(settings.STATIC_ROOT, static_path)
                    if os.path.exists(full_path):
                        image_url = food.image_url
                else:
                    # 外部URL，直接使用
                    image_url = food.image_url

            # 2. 如果FoodItem.image_url不存在或文件不存在，检查FoodPhotoBinding表
            if image_url == "/static/img/food/default-food.svg":
                try:
                    photo_binding = (
                        FoodPhotoBinding.objects.filter(food_item=food, is_active=True)
                        .order_by("-accuracy_score", "-created_at")
                        .first()
                    )

                    if photo_binding and photo_binding.photo_url:
                        # 检查绑定的照片文件是否存在
                        if photo_binding.photo_url.startswith("/media/"):
                            # 媒体文件路径
                            media_path = photo_binding.photo_url.replace("/media/", "")
                            full_path = os.path.join(settings.MEDIA_ROOT, media_path)
                            if os.path.exists(full_path):
                                image_url = photo_binding.photo_url
                        elif photo_binding.photo_url.startswith("/static/"):
                            # 静态文件路径
                            static_path = photo_binding.photo_url.replace("/static/", "")
                            full_path = os.path.join(settings.STATIC_ROOT, static_path)
                            if os.path.exists(full_path):
                                image_url = photo_binding.photo_url
                        else:
                            # 外部URL，直接使用
                            image_url = photo_binding.photo_url
                except Exception as e:
                    logger.warning(f"检查食物绑定照片失败: {str(e)}")

            # 3. 如果还是没有图片，检查静态文件
            if image_url == "/static/img/food/default-food.svg":
                image_filename = f"{food.name}.jpg"
                image_path = os.path.join(settings.STATIC_ROOT, "img", "food", image_filename)

                if os.path.exists(image_path):
                    image_url = f"/static/img/food/{image_filename}"

            return {
                "id": food.id,
                "name": food.name,
                "english_name": "",  # FoodItem模型没有这个字段
                "cuisine": food.cuisine,
                "meal_type": food.meal_types[0] if food.meal_types else "main",  # 取第一个餐型
                "calories": int(food.calories),
                "ingredients": food.ingredients,
                "description": food.description,
                "image_url": image_url,
                "difficulty": food.difficulty,
                "cooking_time": food.cooking_time,
                "health_score": _calculate_food_health_score(food),
                "nutrition": {
                    "protein": food.protein,
                    "fat": food.fat,
                    "carbohydrates": food.carbohydrates,
                    "dietary_fiber": food.fiber,
                    "sugar": food.sugar,
                    "sodium": food.sodium,
                    "calcium": 0,  # FoodItem模型没有这个字段
                    "iron": 0,  # FoodItem模型没有这个字段
                    "vitamin_c": 0,  # FoodItem模型没有这个字段
                },
                "tags": food.tags,
                "is_vegetarian": "素食" in food.tags if food.tags else False,
                "is_high_protein": "高蛋白" in food.tags if food.tags else False,
                "is_low_carb": "低碳水" in food.tags if food.tags else False,
            }

        session = None
        record_meal_type = meal_type if meal_type in {"breakfast", "lunch", "dinner", "snack"} else "lunch"
        # 构建推荐结果
        recommendation = {
            "food": food_to_dict(selected_food),
            "reason": random.choice(reasons),
            "confidence": random.randint(70, 95),
            "alternatives": [food_to_dict(f) for f in alternatives],
            "generated_at": datetime.now().isoformat(),
            "session_id": None,
            "nutrition_summary": {
                "macronutrients": {
                    "protein": (
                        round((selected_food.protein * 4 / selected_food.calories) * 100, 1)
                        if selected_food.calories > 0
                        else 0
                    ),
                    "fat": (
                        round((selected_food.fat * 9 / selected_food.calories) * 100, 1) if selected_food.calories > 0 else 0
                    ),
                    "carbs": (
                        round((selected_food.carbohydrates * 4 / selected_food.calories) * 100, 1)
                        if selected_food.calories > 0
                        else 0
                    ),
                },
                "health_score": _calculate_food_health_score(selected_food),  # 动态计算健康评分
                "is_healthy": True,  # 默认认为是健康的
            },
        }

        # 记录推荐日志 - 使用FoodHistory模型
        if request.user.is_authenticated:
            # 创建随机会话记录
            session = FoodRandomizationSession.objects.create(
                user=request.user,
                meal_type=record_meal_type,
                cuisine_preference=cuisine_type if cuisine_type != "all" else "mixed",
                status="completed",
                selected_food=selected_food,
                alternative_foods=[alt_food.id for alt_food in alternatives],
                completed_at=datetime.now(),
            )

            # 创建主推荐记录
            FoodHistory.objects.create(
                user=request.user,
                session=session,
                food_item=selected_food,
                meal_type=record_meal_type,
                rating=None,  # 初始没有评分
                feedback="",
                was_cooked=False,
            )

            # 为备选食物也创建日志记录
            for alt_food in alternatives:
                FoodHistory.objects.create(
                    user=request.user,
                    session=session,
                    food_item=alt_food,
                    meal_type=record_meal_type,
                    rating=None,
                    feedback="",
                    was_cooked=False,
                )
            recommendation["session_id"] = session.id

        logger.info(f"食物随机推荐: 选择 {selected_food.name} (ID: {selected_food.id})")

        return JsonResponse({"success": True, "recommendation": recommendation})

    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "无效的JSON数据"}, status=400)
    except Exception as e:
        logger.error(f"食物随机推荐失败: {str(e)}")
        return JsonResponse({"success": False, "error": f"推荐失败: {str(e)}"}, status=500)


@csrf_exempt
@require_http_methods(["GET"])
def food_randomizer_statistics_api(request):
    """食物随机器统计API - 使用数据库数据"""
    try:
        # 获取总体统计 - 使用FoodItem模型
        total_foods = FoodItem.objects.count()
        total_recommendations = FoodHistory.objects.count()

        # 按菜系统计
        cuisine_stats = {}
        for cuisine, display_name in FoodItem.CUISINE_CHOICES:
            count = FoodItem.objects.filter(cuisine=cuisine).count()
            if count > 0:
                cuisine_stats[cuisine] = count

        # 按餐型统计。SQLite 不支持 JSONField contains 查询。
        meal_type_stats = {}
        for food in FoodItem.objects.only("meal_types"):
            for meal_type in food.meal_types or []:
                meal_type_stats[meal_type] = meal_type_stats.get(meal_type, 0) + 1

        # 最受欢迎的食物
        popular_food = FoodItem.objects.order_by("-popularity_score").first()

        # 用户特定统计（如果用户已登录）
        user_stats = {}
        if request.user.is_authenticated:
            user_recommendations = FoodHistory.objects.filter(user=request.user).count()
            user_stats = {"total_recommendations": user_recommendations, "favorite_cuisine": None, "healthy_choices": 0}

            # 用户最喜欢的菜系
            if user_recommendations > 0:
                user_cuisine_stats = (
                    FoodHistory.objects.filter(user=request.user)
                    .values("food_item__cuisine")
                    .annotate(count=models.Count("food_item__cuisine"))
                    .order_by("-count")
                    .first()
                )

                if user_cuisine_stats:
                    user_stats["favorite_cuisine"] = user_cuisine_stats["food_item__cuisine"]

            # 健康选择统计（所有食物都认为是健康的）
            user_stats["healthy_choices"] = user_recommendations

        # 周使用统计（最近7天）
        weekly_usage = []
        for i in range(7):
            date = datetime.now().date() - timedelta(days=i)
            count = FoodHistory.objects.filter(created_at__date=date).count()
            weekly_usage.append({"date": date.isoformat(), "count": count})
        weekly_usage.reverse()  # 按时间顺序排列

        stats_data = {
            "total_foods": total_foods,
            "total_recommendations": total_recommendations,
            "most_popular_food": popular_food.name if popular_food else None,
            "cuisine_distribution": cuisine_stats,
            "meal_type_distribution": meal_type_stats,
            "weekly_usage": weekly_usage,
            "user_stats": user_stats,
            "health_metrics": {
                "healthy_foods_count": FoodItem.objects.count(),  # 所有食物都认为是健康的
                "vegetarian_foods_count": sum("素食" in (food.tags or []) for food in FoodItem.objects.only("tags")),
                "high_protein_foods_count": sum("高蛋白" in (food.tags or []) for food in FoodItem.objects.only("tags")),
            },
        }

        logger.info(f"获取食物随机器统计: 用户 {request.user.username if request.user.is_authenticated else 'Anonymous'}")

        return JsonResponse({"success": True, "stats": stats_data})

    except Exception as e:
        logger.error(f"获取食物随机器统计失败: {str(e)}")
        return JsonResponse({"success": False, "error": f"获取统计数据失败: {str(e)}"}, status=500)


@csrf_exempt
@require_http_methods(["GET"])
def food_randomizer_history_api(request):
    """食物随机器历史API - 使用数据库数据"""
    try:
        # 获取查询参数
        limit = int(request.GET.get("limit", 20))
        offset = int(request.GET.get("offset", 0))

        if request.user.is_authenticated:
            # 获取用户的推荐历史
            queryset = FoodHistory.objects.filter(user=request.user).select_related("food_item").order_by("-created_at")

            total_count = queryset.count()
            records = queryset[offset : offset + limit]

            history_records = []
            for record in records:
                # 获取绑定的图片
                binding = FoodPhotoBinding.objects.filter(food_item=record.food_item).first()
                image_url = f"/static/img/food/{binding.photo_name}" if binding else "/static/img/food/default-food.svg"

                history_records.append(
                    {
                        "id": record.id,
                        "food_name": record.food_item.name,
                        "cuisine": record.food_item.cuisine,
                        "meal_type": record.meal_type,
                        "calories": int(record.food_item.calories),
                        "health_score": _calculate_food_health_score(record.food_item),
                        "rating": record.rating,
                        "selected": True,  # FoodHistory记录的都是被选择的
                        "created_at": record.created_at.isoformat(),
                        "session_id": record.session_id,
                        "image_url": image_url,
                        "nutrition_summary": {
                            "calories": record.food_item.calories,
                            "protein": record.food_item.protein,
                            "fat": record.food_item.fat,
                            "carbohydrates": record.food_item.carbohydrates,
                            "fiber": record.food_item.fiber,
                            "sodium": 0,
                        },
                    }
                )
        else:
            # 如果用户未登录，返回空历史
            total_count = 0
            history_records = []

        logger.info(
            f"获取食物随机器历史: 用户 {request.user.username if request.user.is_authenticated else 'Anonymous'}, 返回 {len(history_records)} 条记录"
        )

        return JsonResponse(
            {
                "success": True,
                "history": history_records,
                "pagination": {
                    "total": total_count,
                    "limit": limit,
                    "offset": offset,
                    "has_more": offset + limit < total_count,
                },
            }
        )

    except Exception as e:
        logger.error(f"获取食物随机器历史失败: {str(e)}")
        return JsonResponse({"success": False, "error": f"获取历史失败: {str(e)}"}, status=500)


@csrf_exempt
@require_http_methods(["POST"])
@login_required
def food_randomizer_rate_api(request):
    """食物随机器评分API"""
    try:
        data = json.loads(request.body)
        session_id = data.get("session_id")
        rating = data.get("rating")
        feedback = data.get("feedback", "")

        # 验证评分范围
        if rating is None or rating < 1 or rating > 5:
            return JsonResponse({"success": False, "error": "评分必须在1-5之间"}, status=400)

        # 查找对应的推荐记录
        if session_id:
            # 新版使用真实的 FoodRandomizationSession 主键；兼容旧版时间戳。
            try:
                log_record = (
                    FoodHistory.objects.filter(user=request.user, session_id=int(session_id)).order_by("-created_at").first()
                )
            except (TypeError, ValueError):
                log_record = None
            if not log_record:
                try:
                    from datetime import datetime, timedelta

                    from django.utils import timezone

                    session_datetime = datetime.fromisoformat(str(session_id).replace("Z", "+00:00"))
                    if session_datetime.tzinfo is None:
                        session_datetime = timezone.make_aware(session_datetime)
                    time_range = timedelta(minutes=1)
                    log_record = (
                        FoodHistory.objects.filter(
                            user=request.user,
                            created_at__range=[session_datetime - time_range, session_datetime + time_range],
                        )
                        .order_by("-created_at")
                        .first()
                    )
                except (ValueError, TypeError):
                    log_record = None
            if not log_record:
                log_record = FoodHistory.objects.filter(user=request.user).order_by("-created_at").first()
        else:
            # 查找用户最新的推荐记录
            log_record = FoodHistory.objects.filter(user=request.user).order_by("-created_at").first()

        if not log_record:
            return JsonResponse({"success": False, "error": "未找到对应的推荐记录"}, status=404)

        # 更新评分和反馈
        log_record.rating = rating
        log_record.feedback = feedback
        log_record.save()

        # 更新食物的受欢迎度评分
        if log_record.food_item:
            # 计算该食物的平均评分
            all_ratings = FoodHistory.objects.filter(food_item=log_record.food_item, rating__isnull=False).values_list(
                "rating", flat=True
            )

            if all_ratings:
                avg_rating = sum(all_ratings) / len(all_ratings)
                # 将评分转换为0-1范围并更新popularity_score
                log_record.food_item.popularity_score = avg_rating / 5.0
                log_record.food_item.save()

        return JsonResponse(
            {
                "success": True,
                "message": "评分提交成功",
                "data": {
                    "session_id": session_id,
                    "rating": rating,
                    "feedback": feedback,
                    "food_name": log_record.food_item.name if log_record.food_item else None,
                },
            }
        )

    except Exception as e:
        logger.error(f"食物随机器评分失败: {str(e)}")
        return JsonResponse({"success": False, "error": f"评分提交失败: {str(e)}"}, status=500)
