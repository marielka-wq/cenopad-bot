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
        try:
            response = await self.client.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            # Логируем тело ответа при ошибке для отладки
            logger.error(
                "HTTP Error %s: %s",
                e.response.status_code,
                e.response.text[:500],
            )
            raise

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
        """Ответ на нажатие кнопки через notification."""
        if notification:
            logger.info("Callback notification: %s", notification)
        if message:
            logger.info("Callback message update requested")
        return {"ok": True}

    # ---------------------------------------------------------
    # ОТПРАВКА СООБЩЕНИЙ
    # ---------------------------------------------------------

    async def send_user_text(self, user_id: int, text: str, keyboards: list = None):
        """Отправка текстового сообщения пользователю."""
        data = {"text": text}
        if keyboards:
            data["attachments"] = keyboards
        return await self.request(
            "POST", "/messages", json=data, params={"user_id": user_id}
        )

    async def send_text(self, chat_id: str, text: str, attachments: list = None):
        """Отправка сообщения в чат/канал."""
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
        """Отправка товара в чат — текст + фото.
        image_paths — список URL изображений (например, от ImgBB).
        """
        attachments = []

        # Скачиваем и загружаем фото в MAX
        if image_paths:
            for image_url in image_paths[:11]:  # Максимум 11 фото
                try:
                    logger.info("Начинаю загрузку фотографии: %s", image_url)
                    token = await self.upload_image(image_url)
                    attachments.append({
                        "type": "image",
                        "payload": {"token": token},
                    })
                    logger.info("Фотография успешно загружена")
                except Exception:
                    logger.exception("Ошибка загрузки фотографии: %s", image_url)

        # Формируем текст сообщения
        text = f"🔥 {product.title}\n\n"
        if product.description:
            text += f"{product.description}\n\n"
        text += f"💰 Цена: {product.price_rub} ₽\n"
        text += f"📦 В наличии: {product.available_qty} шт."
        if product.compare_url:
            text += f"\n\n🔗 Сравнить цену: {product.compare_url}"

        data = {
            "text": text,
            "attachments": attachments if attachments else None,
        }

        logger.info(
            "Публикация товара: id=%s; фотографий=%s",
            product.id,
            len(attachments),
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
        """Двухэтапная загрузка файла в MAX."""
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
