"""离线验证序列号提取及卡券冲突。运行 python -m unittest scripts.test_serial_formats。"""
import unittest
from unittest.mock import AsyncMock, patch

from Message.handlers.voucher_handler import (
    _extract_coupon,
    _extract_coupon_strict,
    _extract_imei,
    _extract_serial,
)


class SerialFormatTests(unittest.TestCase):
    def test_huawei_and_samsung_standalone(self):
        for serial in ("82F0226A29001200", "R1XW234567S"):
            with self.subTest(serial=serial):
                self.assertEqual(_extract_serial(serial), serial)
                self.assertEqual(_extract_serial(f"设备信息\n{serial}\n序列号"), serial)

    def test_labeled_serials(self):
        for label in ("SN:", "S/N：", "Serial Number ", "序列号："):
            with self.subTest(label=label):
                self.assertEqual(_extract_serial(f"{label}82F0226A29001200"), "82F0226A29001200")
        self.assertEqual(_extract_serial("SN: 12345678901"), "12345678901")

    def test_preserve_android_o(self):
        self.assertEqual(_extract_serial("SN: R0XWO34567S"), "R0XWO34567S")

    def test_existing_apple_and_imei(self):
        self.assertEqual(_extract_serial("型号 MQ1C3CH/A\nD06X14PJCF"), "D06X14PJCF")
        self.assertEqual(_extract_serial("D06 X14 PJCF"), "D06X14PJCF")
        self.assertEqual(_extract_imei("IMEI: 355549350322480"), "355549350322480")

    def test_coupon_and_boundaries(self):
        self.assertIsNone(_extract_serial("12345678901"))
        self.assertEqual(_extract_coupon("12345678901"), "12345678901")
        self.assertIsNone(_extract_serial("X82F0226A29001200X"))
        serial = _extract_serial("SN: 12345678901\n卡券: 998877665544")
        self.assertEqual(serial, "12345678901")
        self.assertEqual(_extract_coupon("SN: 12345678901\n卡券: 998877665544", serial), "998877665544")
        self.assertEqual(_extract_coupon_strict("SN: 12345678901\n卡券: 998877665544", serial), "998877665544")

    def test_serial_digits_are_not_coupon(self):
        text = "82F0226A29001200"
        serial = _extract_serial(text)
        self.assertIsNone(_extract_coupon(text, serial))
        self.assertIsNone(_extract_coupon_strict(text, serial))


class ImageSerialTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_ocr_handoff(self):
        from bridge.context import Context, ContextType
        from Message.handlers.ai_handler import AIReplyHandler

        class FakeBot:
            recognize_image = AsyncMock()

        bot = FakeBot()
        handler = AIReplyHandler(bot=bot)
        context = Context(type=ContextType.IMAGE, content="https://example.invalid/image")
        metadata = {"shop_id": "shop", "user_id": "user", "from_uid": "buyer"}
        for serial in ("82F0226A29001200", "R1XW234567S"):
            with self.subTest(serial=serial):
                bot.recognize_image.return_value = f"序列号：{serial}"
                with patch("Message.handlers.voucher_handler.VoucherDetectionHandler._get_pending_order_state", return_value=None), patch("Message.handlers.voucher_handler.VoucherDetectionHandler.handle", new_callable=AsyncMock, return_value=True) as handle:
                    self.assertIsNone(await handler._get_ai_reply_with_image("https://example.invalid/image", context, metadata))
                    self.assertEqual(handle.await_args.args[1]["_image_sn"], serial)
                    self.assertIsNone(handle.await_args.args[1]["_image_coupon"])


if __name__ == "__main__":
    unittest.main()
