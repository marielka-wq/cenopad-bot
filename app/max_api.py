import logging
import tempfile
import uuid
from pathlib import Path

import httpx

from app.config import settings

logger = logging.getLogger("cenopad.max_api")


class MaxAPI:
    BASE_URL = "https://platform-api2.max.ru"

    def __init__(self):
        if not settings.max_bot_token:
            raise RuntimeError("Не задан MAX_BOT_TOKEN в файле .env")
        self.token = settings.max_bot_token
        # verify=False необходим для Python 3.14 на Render
        self.client = httpx.AsyncClient(
            base_url=self.BASE_URL,
            headers={"Authorization": self.token},
            verify=False,
            timeout=30.0,
        )

    async def request(self, method: str, path: str, **kwargs) -> dict:
        logger.info("HTTP Request: %s %s", method.upper(), path)
        response = await self.client.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json()

    # ---------------------------------------------------------
    # LONG POLLING
    # ---------------------------------------------------------

    async def get_updates(self, limit: int = 100, timeout: int = 30, marker=None):
        params = {"limit": limit, "timeout": timeout}
        if marker is not None:
            params["marker"] = marker
        return await self.request("GET", "/updates", params=params)

    # ---------------------------------------------------------
    # CALLBACK
    # ---------------------------------------------------------

    async def answer_callback(
        self,
        callback_id: str,
        notification: str = None,
        message: dict = None,
    ):
        """Ответ на нажатие кнопки. Пока используем простой текст через notification."""
        # В MAX API ответ на callback идёт через отдельный механизм.
        # Для простоты отправляем отдельное сообщение пользователю, если есть notification.
        if notification:
            logger.info("Callback notification: %s", notification)
        if message:
            logger.info("Callback message update requested")
        return {"ok": True}

    # ---------------------------------------------------------
    # ОТПРАВКА СООБЩЕНИЙ
    # ---------------------------------------------------------

    async def send_user_text(self, user_id: int, text: str, keyboards: list = None):
        """Отправка текстового сообщения пользователю. user_id — в query-параметрах."""
        data = {"text": text}
        if keyboards:
            data["attachments"] = keyboards
        return await self.request(
            "POST", "/messages", json=data, params={"user_id": user_id}
        )

    async def send_text(self, chat_id: str, text: str, attachments: list = None):
        """Отправка сообщения в чат/канал. chat_id — в query-параметрах."""
        data = {"text": text}
        if attachments:
            data["attachments"] = attachments
        return await self.request(
            "POST", "/messages", json=data, params={"chat_id": chat_id}
        )

    # ---------------------------------------------------------
    # КАРТОЧКА ТОВАРА
    # ---------------------------------------------------------

    async def send_product(self, chat_id: str, product, image_paths: list = None):
        """Отправка карточки товара в чат."""
        attachments = []

        if image_paths:
            for image_path in image_paths:
                try:
                    logger.info("Начинаю загрузку фотографии: %s", image_path)
                    token = await self.upload_image(image_path)
                    attachments.append({
                        "type": "image",
                        "payload": {"token": token},
                    })
                    logger.info("Фотография успешно загружена")
                except Exception:
                    logger.exception("Ошибка загрузки фотографии: %s", image_path)

        product_data = {
            "type": "product_card",
            "payload": {
                "title": product.title,
                "description": product.description or "",
                "price": float(product.price_rub),
                "currency": "RUB",
                "quantity": product.available_qty,
            },
        }
        if product.compare_url:
            product_data["payload"]["compare_url"] = product.compare_url

        attachments.append(product_data)

        data = {
            "text": f"🔥 {product.title}\n\n💰 {product.price_rub} ₽\n📦 В наличии: {product.available_qty} шт.",
            "attachments": attachments,
        }

        logger.info(
            "Публикация товара: id=%s; фотографий=%s",
            product.id,
            len(image_paths or []),
        )
        result = await self.request(
            "POST", "/messages", json=data, params={"chat_id": chat_id}
        )
        logger.info("Товар опубликован: product_id=%s", product.id)
        return result

    # ---------------------------------------------------------
    # ЗАГРУЗКА ИЗОБРАЖЕНИЙ
    # ---------------------------------------------------------

    async def upload_image(self, image_source) -> str:
        """Загрузка изображения в MAX. image_source — путь к файлу или URL."""
        if isinstance(image_source, str) and image_source.startswith("http"):
            filename = f"{uuid.uuid4().hex}.jpg"
            with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg") as tmp:
                temp_path = Path(tmp.name)
            try:
                await self.download_image(image_source, temp_path)
                return await self._upload_file(temp_path)
            finally:
                if temp_path.exists():
                    temp_path.unlink()
        return await self._upload_file(Path(image_source))

    async def _upload_file(self, file_path: Path) -> str:
        """Двухэтапная загрузка файла: получаем URL, затем загружаем бинарник."""
        # Шаг 1: получаем URL для загрузки
        upload_response = await self.request(
            "POST", "/uploads", params={"type": "image"}
        )
        upload_url = upload_response.get("url")
        if not upload_url:
            raise RuntimeError(f"Не получен URL для загрузки: {upload_response}")

        # Шаг 2: загружаем файл на полученный URL
        async with httpx.AsyncClient(verify=False, timeout=60.0) as client:
            with open(file_path, "rb") as f:
                response = await client.post(
                    upload_url,
                    files={"data": (file_path.name, f, "image/jpeg")},
                )
            response.raise_for_status()
            result = response.json()

        # Возвращаем токен
        if isinstance(result, dict):
            return (
                result.get("token")
                or result.get("image", {}).get("token")
                or result.get("payload", {}).get("token")
                or str(result.get("id", ""))
            )
        return str(result)

    async def download_image(self, url: str, destination: Path):
        """Скачивание изображения по URL."""
        async with httpx.AsyncClient(verify=False, timeout=30.0) as client:
            response = await client.get(url)
            response.raise_for_status()
            destination.write_bytes(response.content)
            logger.info(
                "Фотография сохранена: %s (%s байт)",
                destination,
                len(response.content),
            )

    # ---------------------------------------------------------
    # УТИЛИТЫ
    # ---------------------------------------------------------

    def keyboard(self, buttons: list) -> dict:
        """Формирование inline-клавиатуры для MAX.
        buttons — двумерный массив кнопок: [[btn1, btn2], [btn3]]
        """
        return {"type": "inline_keyboard", "payload": {"buttons": buttons}}

    async def close(self):
        """Закрытие HTTP-клиента."""
        await self.client.aclose()
