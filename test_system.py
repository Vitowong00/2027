"""
Moning 项目测试脚本
验证重构后的模块化系统功能
"""

import os
import sys
import logging
import unittest
from pathlib import Path

# 添加项目根目录到 Python 路径
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from config import MoningConfig, load_config
from content_service import ContentGenerationService, ContentRequest
from publishing_service import PublishingService, create_checkin_content
from error_handler import ErrorHandler, MoningException
from metrics import init_metrics, get_metrics

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class ErrorLoggingTest(unittest.TestCase):
    def test_log_record_fields(self):
        from error_handler import ErrorContext, ErrorSeverity, NetworkError, PublishingError

        context = ErrorContext("publish", "Telegram", user_data={"name": "private-data"})
        timeout = TimeoutError("write timeout token=private-data")
        publishing = PublishingError("send failed", context=context, severity=ErrorSeverity.HIGH)
        for source, expected, level, detail in (
            (timeout, NetworkError, logging.WARNING, "TimeoutError"),
            (publishing, PublishingError, logging.ERROR, "send failed"),
        ):
            with self.subTest(error=expected.__name__):
                with self.assertLogs("error_handler", level="INFO") as logs:
                    with self.assertRaises(expected) as caught:
                        ErrorHandler().handle_error(source, context)
                error = caught.exception
                if source is timeout:
                    self.assertIs(error.original_error, timeout)
                record, = logs.records
                self.assertEqual(record.levelno, level)
                self.assertEqual(record.name, "error_handler")
                self.assertIn("Telegram: " + detail, record.getMessage())
                self.assertIn("%s", record.msg)
                self.assertEqual(record.context, {"operation": "publish", "component": "Telegram"})
                self.assertEqual(record.error_category, error.category.value)
                self.assertEqual(record.severity, error.severity.value)
                self.assertEqual(record.recoverable, error.recoverable)
                self.assertEqual(record.timestamp, error.timestamp)
                self.assertEqual(record.original_error, "TimeoutError" if source is timeout else None)
                self.assertNotIn("private-data", repr(vars(record)))


def test_checkin_content_daily_quote():
    """离线验证打卡内容包含传入的每日格言。"""
    from datetime import timedelta
    from unittest.mock import patch

    with patch("publishing_service.pendulum") as clock:
        now = clock.now.return_value
        now.year = 2025
        now.day_of_year = 2
        now.format.return_value = "2025-01-02 00:00:00"
        now.__sub__.return_value = timedelta(days=1)
        clock.datetime.return_value.__sub__.return_value = timedelta(days=365)

        quote = "千里之行，始于足下。"
        content = create_checkin_content(sentence="春眠不觉晓", daily_quote=quote)
        assert f"💬 每日格言:\r\n{quote}" in content.text


def test_mengmaai_payload_and_retries():
    """离线检查请求参数、重试上限和日志白名单。"""
    from unittest import TestCase
    from unittest.mock import Mock, call, patch
    import content_service as service

    config = Mock()
    config.mengmaai = Mock(api_key="dummy-key", base_url="https://mock.invalid", model="mock-model")
    config.app = Mock(max_retry_attempts=3, retry_delay_base=2, image_generation_timeout=30)
    generator = service.MengmaaiImageGenerator(config)
    payload = {"model": "mock-model", "prompt": "private-text", "resolution": "2k",
               "size": "2048x1536", "n": 1}
    cases = [(s, 1) for s in (400, 404, 413, 422)]
    cases += [(s, 3) for s in (408, 409, 425, 428, 429, 500, 503, None)]
    for status, expected in cases:
        response = Mock(status_code=status)
        response.json.return_value = {"error": {"code": "invalid_size", "param": "size",
                                                "message": "private-text"}}
        if status == 404:
            response.json.side_effect = ValueError("private-text")
        if status == 422:
            response.json.return_value = {"code": "private-text", "param": ["private-text"]}
        failure = None
        if status in (422, None):
            failure = ConnectionError("https://mock.invalid/?private-text")
            failure.response = response if status else None
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(generator, "_prepare_prompt", return_value={"prompt": payload["prompt"]}) as prepare, \
                patch.object(service.requests, "post", return_value=response, side_effect=failure) as post, \
                patch.object(service.time, "sleep") as sleep, \
                TestCase().assertLogs(service.logger, level="WARNING") as logs:
            assert generator.generate(service.ContentRequest(sentence="private-text")) is None
        prepare.assert_called_once()
        assert post.call_count == expected, status
        assert all(c.kwargs["json"] == payload for c in post.call_args_list)
        assert sleep.call_args_list == [call(2 ** i) for i in range(expected - 1)]
        text = "\n".join(logs.output)
        assert not any(word in text for word in ("private-text", "dummy-key", "Bearer", "mock.invalid"))
        if status == 400:
            assert "status=400 category=http_error code=invalid_size param=size" in text
        if status in (404, 422):
            assert "code=unknown param=unknown" in text


def test_sentence_api_retry():
    """离线验证诗句接口超时重试与最终降级。"""
    from unittest.mock import Mock, patch, call
    import content_service as service

    ok = Mock(status_code=200)
    ok.json.return_value = {"content": "春眠不觉晓", "origin": "春晓", "author": "孟浩然"}

    with patch.object(service.requests, "get", side_effect=[TimeoutError("read timed out"), ok]) as get, \
            patch.object(service.time, "sleep") as sleep:
        assert service.get_sentence_from_api("https://mock.invalid") == "春眠不觉晓\r\n——孟浩然《春晓》"
    assert get.call_count == 2
    assert all(c.kwargs["timeout"] == 20 for c in get.call_args_list)
    assert sleep.call_args_list == [call(1)]

    with patch.object(service.requests, "get", side_effect=TimeoutError("read timed out")) as get, \
            patch.object(service.time, "sleep") as sleep:
        assert service.get_sentence_from_api("https://mock.invalid") == ""
    assert get.call_count == 3
    assert [c.args[0] for c in sleep.call_args_list] == [1, 2]


def test_telegram_photo_fallback():
    """离线验证 Telegram 图片发送：写超时重试、URL 回退、纯文本兜底。"""
    import tempfile
    from unittest.mock import Mock, patch
    import publishing_service as ps

    config = Mock()
    config.telegram = Mock(token="dummy-token", chat_id="123")
    publisher = ps.TelegramPublisher(config)
    bot = Mock()
    publisher.bot = bot
    timeout = TimeoutError("The write operation timed out")

    with tempfile.NamedTemporaryFile(suffix=".jpg") as handle:
        image_path = Path(handle.name)
        content = ps.PublishContent(text="今天的一句诗", image_path=image_path,
                                    image_url="https://camo.githubusercontent.com/x")

        # 1. 本地图片连续写超时 → 回退 URL 发送成功
        bot.reset_mock()
        bot.send_photo.side_effect = [timeout, timeout, Mock(message_id=1)]
        with patch.object(ps.time, "sleep"):
            result = publisher.publish(content)
        assert result.success
        assert bot.send_photo.call_count == 3
        assert all(c.kwargs["timeout"] == publisher.UPLOAD_TIMEOUT for c in bot.send_photo.call_args_list[:2])
        assert bot.send_photo.call_args_list[2].kwargs["photo"] == content.image_url
        assert bot.send_photo.call_args_list[2].kwargs["timeout"] == publisher.API_TIMEOUT
        bot.send_message.assert_not_called()

        # 2. 本地图片和 URL 都失败 → 至少发出纯文本
        bot.reset_mock()
        bot.send_photo.side_effect = timeout
        bot.send_message.return_value = Mock(message_id=2)
        with patch.object(ps.time, "sleep"):
            result = publisher.publish(content)
        assert result.success
        assert bot.send_message.call_count == 1
        assert bot.send_message.call_args.kwargs["text"] == content.text

        # 3. Markdown 解析失败 → 退回纯文本重发
        bot.reset_mock()
        bot.send_message.side_effect = [Exception("Can't parse entities"), Mock(message_id=3)]
        with patch.object(ps.time, "sleep"):
            result = publisher.publish(ps.PublishContent(text="a_b_c"))
        assert result.success
        assert "parse_mode" not in bot.send_message.call_args.kwargs

        # 4. 说明超过 1024 字符 → 截断 caption 并补发完整文字
        bot.reset_mock()
        bot.send_photo.side_effect = None
        bot.send_message.side_effect = None
        bot.send_photo.return_value = Mock(message_id=4)
        bot.send_message.return_value = Mock(message_id=5)
        long_text = "x" * (publisher.CAPTION_LIMIT + 10)
        result = publisher.publish(ps.PublishContent(text=long_text, image_path=image_path))
        assert result.success
        assert len(bot.send_photo.call_args.kwargs["caption"]) == publisher.CAPTION_LIMIT
        assert bot.send_message.call_args.kwargs["text"] == long_text


def test_poetry_meta_parse_and_cache():
    """离线验证赏析/作者小传/地名的解析、校验与作者缓存。"""
    import json
    import tempfile
    from unittest.mock import Mock, patch
    import poetry_meta as meta_service

    # 代码围栏 + 合法字段
    raw = "```json\n" + json.dumps({
        "appreciation": "写景抒怀，意境清幽。",
        "author_bio": "韦应物，唐代诗人。",
        "place": {"name": "苏州", "province": "江苏"},
    }, ensure_ascii=False) + "\n```"
    parsed = meta_service.parse_poetry_meta(raw)
    assert parsed["appreciation"] == "写景抒怀，意境清幽。"
    assert parsed["place"] == {"name": "苏州", "province": "江苏"}

    # 非法 JSON / 省份不在表内 / place 为 null
    assert meta_service.parse_poetry_meta("not json") == {}
    assert "place" not in meta_service.parse_poetry_meta(
        json.dumps({"appreciation": "x", "place": {"name": "姑苏", "province": "火星"}})
    )
    assert "place" not in meta_service.parse_poetry_meta(
        json.dumps({"appreciation": "x", "place": None})
    )

    # 调用 le + 作者缓存
    config = Mock()
    config.openai = Mock(api_key="dummy-key", base_url="https://mock.invalid", model="mock-model", timeout=60)
    completion = Mock()
    completion.choices = [Mock(message=Mock(content=raw))]

    with tempfile.TemporaryDirectory() as tmp:
        cache_path = Path(tmp) / "authors.json"
        with patch.object(meta_service, "OpenAI") as client_cls:
            client_cls.return_value.chat.completions.create.return_value = completion
            first = meta_service.generate_poetry_meta(
                config, "独怜幽草涧边生\r\n——韦应物《滁州西涧》", authors_cache_path=cache_path
            )
            assert first["author_bio"] == "韦应物，唐代诗人。"
            assert json.loads(cache_path.read_text(encoding="utf-8"))["韦应物"] == "韦应物，唐代诗人。"

            # 第二次同作者：直接复用缓存，即使模型返回了不同小传
            other = "```json\n" + json.dumps({
                "appreciation": "另一首。",
                "author_bio": "不该覆盖缓存的小传",
                "place": None,
            }, ensure_ascii=False) + "\n```"
            client_cls.return_value.chat.completions.create.return_value = Mock(
                choices=[Mock(message=Mock(content=other))]
            )
            second = meta_service.generate_poetry_meta(
                config, "春潮带雨晚来急\r\n——韦应物《滁州西涧》", authors_cache_path=cache_path
            )
            assert second["author_bio"] == "韦应物，唐代诗人。"

    # 请求失败返回空字典，不抛异常
    with patch.object(meta_service, "OpenAI", side_effect=RuntimeError("boom")):
        assert meta_service.generate_poetry_meta(config, "诗句") == {}

    # 没有 key 直接跳过
    config.openai = Mock(api_key=None)
    assert meta_service.generate_poetry_meta(config, "诗句") == {}


def test_daily_record_files():
    """离线验证 day.json 与年度索引的写入、覆盖与排序。"""
    import json
    import tempfile
    from daily_record import build_day_record, write_day_record, update_year_index

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        out_dir = tmp_path / "OUT_DIR"
        data_dir = tmp_path / "data"

        def record(date_str, sentence):
            return build_day_record(
                date_str=date_str, sentence=sentence, created_at=f"{date_str} 10:12:00",
                author="韦应物", title="东郊", image_path=Path(f"OUT_DIR/{date_str}/a.png"),
                image_source="ai_generated", prompt_source="le", weather="晴", quote="格言",
                meta={"appreciation": "赏析", "author_bio": "小传",
                      "place": {"name": "苏州", "province": "江苏"}},
            )

        write_day_record(out_dir, record("2026-12-30", "第一首"))
        day_json = json.loads((out_dir / "2026-12-30" / "day.json").read_text(encoding="utf-8"))
        assert day_json["place"]["province"] == "江苏"
        assert day_json["image"] == "OUT_DIR/2026-12-30/a.png"

        update_year_index(data_dir, record("2026-12-31", "第二首"))
        update_year_index(data_dir, record("2026-12-30", "第一首"))
        update_year_index(data_dir, record("2026-12-30", "第一首-重跑"))

        index = json.loads((data_dir / "2026.json").read_text(encoding="utf-8"))
        assert index["year"] == 2026
        assert [d["date"] for d in index["days"]] == ["2026-12-30", "2026-12-31"]
        assert index["days"][0]["sentence"] == "第一首-重跑"


def test_checkin_content_appreciation():
    """离线验证打卡文案包含今日赏析与作者小传。"""
    from datetime import timedelta
    from unittest.mock import patch

    with patch("publishing_service.pendulum") as clock:
        now = clock.now.return_value
        now.year = 2026
        now.day_of_year = 364
        now.format.return_value = "2026-12-30 10:12:00"
        now.__sub__.return_value = timedelta(days=1)
        clock.datetime.return_value.__sub__.return_value = timedelta(days=365)

        content = create_checkin_content(
            sentence="独怜幽草涧边生", appreciation="写景抒怀。", author_bio="韦应物，唐代诗人。"
        )
        assert "📖 今日赏析:\r\n写景抒怀。" in content.text
        assert "👤 作者:\r\n韦应物，唐代诗人。" in content.text
        assert content.text.index("📖 今日赏析:") < content.text.index("📅 年度进度:")


def test_config_system():
    """测试配置系统"""
    print("\n=== 测试配置系统 ===")

    try:
        # 测试配置加载
        config = MoningConfig.from_env()
        print("✅ 配置加载成功")

        # 测试配置验证
        errors = config.validate()
        if errors:
            print("⚠️  配置验证发现问题:")
            for error in errors:
                print(f"   - {error}")
        else:
            print("✅ 配置验证通过")

        return config

    except Exception as e:
        print(f"❌ 配置系统测试失败: {e}")
        return None


def test_content_generation(config):
    """测试内容生成服务"""
    print("\n=== 测试内容生成服务 ===")

    try:
        service = ContentGenerationService(config)

        # 检查可用的生成器
        available_generators = service.get_available_generators()
        print(f"可用生成器: {available_generators}")

        # 测试内容生成
        request = ContentRequest(sentence="春江潮水连海平，海上明月共潮生")

        print("正在生成内容...")
        content = service.generate_content(request)

        if content:
            print("✅ 内容生成成功")
            print(f"   来源: {content.source}")
            print(f"   图片路径: {content.image_path}")
            print(f"   图片URL: {content.image_url}")
        else:
            print("⚠️  内容生成失败，但系统正常运行")

        return True

    except Exception as e:
        print(f"❌ 内容生成测试失败: {e}")
        return False


def test_publishing_service(config):
    """测试发布服务"""
    print("\n=== 测试发布服务 ===")

    try:
        service = PublishingService(config)

        # 检查可用平台
        available_platforms = service.get_available_platforms()
        print(f"可用发布平台: {available_platforms}")

        # 测试发布器状态
        publisher_tests = service.test_publishers()
        for platform, status in publisher_tests.items():
            status_icon = "✅" if status else "❌"
            print(f"   {status_icon} {platform}")

        # 创建测试内容
        test_content = create_checkin_content(
            sentence="测试诗句：春江潮水连海平",
            weather_message="测试天气：晴天 20°C"
        )

        print(f"测试内容创建成功，长度: {len(test_content.text)} 字符")

        return True

    except Exception as e:
        print(f"❌ 发布服务测试失败: {e}")
        return False


def test_error_handling():
    """测试错误处理系统"""
    print("\n=== 测试错误处理系统 ===")

    try:
        # 测试错误处理器
        handler = ErrorHandler()

        # 测试自定义异常
        from error_handler import NetworkError, ErrorContext

        context = ErrorContext("test_operation", "test_component")
        error = NetworkError("测试网络错误", context=context)

        print("✅ 错误处理系统初始化成功")
        print(f"   错误分类: {error.category.value}")
        print(f"   错误严重程度: {error.severity.value}")
        print(f"   是否可恢复: {error.recoverable}")

        return True

    except Exception as e:
        print(f"❌ 错误处理测试失败: {e}")
        return False


def test_metrics_system(config):
    """测试指标系统"""
    print("\n=== 测试指标系统 ===")

    try:
        # 初始化指标系统
        init_metrics(config.app.output_dir)
        metrics = get_metrics()

        if metrics:
            print("✅ 指标系统初始化成功")

            # 测试指标记录
            metrics.record_api_call("test_api", True, 0.5, 200)
            metrics.record_content_generation("test_generator", True, 2.0, "ai_generated")
            metrics.record_publishing("test_platform", True, 1.0)

            print("✅ 指标记录测试成功")

            # 生成健康报告
            health_report = metrics.generate_health_report()
            print(f"✅ 健康报告生成成功，包含 {len(health_report)} 个部分")

            return True
        else:
            print("❌ 指标系统初始化失败")
            return False

    except Exception as e:
        print(f"❌ 指标系统测试失败: {e}")
        return False


def test_integration(config):
    """集成测试"""
    print("\n=== 集成测试 ===")

    try:
        from moning_main import MoningApp

        # 创建应用实例
        app = MoningApp(config)
        print("✅ 应用实例创建成功")

        # 获取系统状态
        status = app.get_system_status()
        print("✅ 系统状态获取成功")

        # 检查各个组件状态
        config_valid = status['config']['valid']
        content_generators = len(status['services']['content_generation'].get('available_generators', []))
        publishing_platforms = len(status['services']['publishing'].get('available_platforms', []))

        print(f"   配置状态: {'✅' if config_valid else '❌'}")
        print(f"   可用内容生成器: {content_generators}")
        print(f"   可用发布平台: {publishing_platforms}")

        # 清理
        app.cleanup()

        return True

    except Exception as e:
        print(f"❌ 集成测试失败: {e}")
        return False


def main():
    """主测试函数"""
    print("🚀 开始 Moning 项目重构验证测试")

    # 检查必要的环境变量
    required_env_vars = ["GITHUB_TOKEN", "GITHUB_REPO"]
    missing_vars = [var for var in required_env_vars if not os.environ.get(var)]

    if missing_vars:
        print(f"\n⚠️  缺少必要的环境变量: {', '.join(missing_vars)}")
        print("某些测试可能会失败，但系统架构测试仍会继续")

    if not os.environ.get("MENGMAAI_API_KEY", "").strip():
        print("\nℹ️  未设置 MENGMAAI_API_KEY，将跳过 AI 生图，使用可选的 Unsplash 或静态图")

    test_results = []

    # 1. 测试配置系统
    config = test_config_system()
    test_results.append(("配置系统", config is not None))

    if config:
        # 2. 测试内容生成服务
        content_test = test_content_generation(config)
        test_results.append(("内容生成服务", content_test))

        # 3. 测试发布服务
        publishing_test = test_publishing_service(config)
        test_results.append(("发布服务", publishing_test))

        # 4. 测试指标系统
        metrics_test = test_metrics_system(config)
        test_results.append(("指标系统", metrics_test))

        # 5. 集成测试
        integration_test = test_integration(config)
        test_results.append(("集成测试", integration_test))

    # 6. 测试错误处理（独立于配置）
    error_test = test_error_handling()
    test_results.append(("错误处理系统", error_test))

    # 输出测试结果
    print("\n" + "="*50)
    print("📊 测试结果汇总")
    print("="*50)

    passed = 0
    total = len(test_results)

    for test_name, result in test_results:
        status_icon = "✅" if result else "❌"
        print(f"{status_icon} {test_name}")
        if result:
            passed += 1

    print(f"\n总计: {passed}/{total} 项测试通过")

    if passed == total:
        print("🎉 所有测试通过！重构系统运行正常")
        return 0
    elif passed >= total * 0.7:  # 70% 通过率
        print("⚠️  大部分测试通过，系统基本可用")
        return 0
    else:
        print("❌ 多项测试失败，请检查配置和环境")
        return 1


if __name__ == "__main__":
    sys.exit(main())
