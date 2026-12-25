import logging
from pathlib import Path

import certifi
import httpx

from app.config import settings

logger = logging.getLogger("cenopad.max_api")


class MaxAPI:
    BASE_URL = "https://platform-api2.max.ru"

    def __init__(self):
        if not settings.max_bot_token:
            raise RuntimeError("Не задан MAX_BOT_TOKEN в файле .env")
        self.token = settings.max_bot_token
        # ✅ Используем certifi для безопасной SSL-проверки
        self.client = httpx.AsyncClient(
            base_url=self.BASE_URL,
            headers={"Authorization": f"Bearer {self.token}"},
            verify=certifi.where(),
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
        data = {"callback_id": callback_id}
        if notification:
            data["notification"] = notification
        if message:
            data["message"] = message
        return await self.request("POST", "/answers", json=data)

    # ---------------------------------------------------------
    # ОТПРАВКА СООБЩЕНИЙ
    # ---------------------------------------------------------

    async def send_user_text(self, user_id: int, text: str, keyboards: list = None):
        data = {"user_id": user_id, "text": text}
        if keyboards:
            data["attachments"] = keyboards
        return await self.request("POST", "/messages", json=data)

    async def send_text(self, chat_id: str, text: str, attachments: list = None):
        data = {"chat_id": chat_id, "text": text}
        if attachments:
            data["attachments"] = attachments
        return await self.request("POST", "/messages", json=data)

    # ---------------------------------------------------------
    # КАРТОЧКА ТОВАРА
    # ---------------------------------------------------------

    async def send_product(self, chat_id: str, product, image_paths: list = None):
        """Отправка карточки товара в чат."""
        attachments = []

        # Сначала загружаем фото и получаем токены
        if image_paths:
            for image_path in image_paths:
                try:
                    logger.info(
                        "Начинаю загрузку фотографии: %s",
                        Path(image_path).name if isinstance(image_path, (str, Path)) else "url",
                    )
                    token = await self.upload_image(image_path)
                    attachments.append({
                        "type": "image",
                        "payload": {"token": token},
                    })
                    logger.info("Фотография успешно загружена: %s", Path(image_path).name if isinstance(image_path, (str, Path)) else "url")
                except Exception:
                    logger.exception("Ошибка загрузки фотографии: %s", image_path)

        # Формируем карточку товара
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
            "chat_id": chat_id,
            "text": f"🔥 {product.title}\n\n💰 {product.price_rub} ₽\n📦 В наличии: {product.available_qty} шт.",
            "attachments": attachments,
        }

        logger.info(
            "Публикация товара: id=%s; фотографий для загрузки=%s",
            product.id,
            len(image_paths or []),
        )
        result = await self.request("POST", "/messages", json=data)
        logger.info("Товар опубликован: product_id=%s; фотографий=%s", product.id, len(image_paths or []))
        return result

    # ---------------------------------------------------------
    # ЗАГРУЗКА ИЗОБРАЖЕНИЙ
    # ---------------------------------------------------------

    async def upload_image(self, image_source) -> str:
        """
        Загрузка изображения в MAX.
        image_source может быть:
        - путём к локальному файлу (str или Path)
        - URL изображения (строка, начинающаяся с http)
        Возвращает token для использования в attachments.
        """
        # Если это URL — сначала скачиваем
        if isinstance(image_source, str) and image_source.startswith("http"):
            import tempfile
            import uuid

            filename = f"{uuid.uuid4().hex}.jpg"
            with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg") as tmp:
                temp_path = Path(tmp.name)

            try:
                await self.download_image(image_source, temp_path)
                return await self._upload_file(temp_path)
            finally:
                if temp_path.exists():
                    temp_path.unlink()

        # Если это локальный файл
        return await self._upload_file(Path(image_source))

    async def _upload_file(self, file_path: Path) -> str:
        """Внутренний метод загрузки файла на сервер MAX."""
        with open(file_path, "rb") as f:
            files = {"file": (file_path.name, f, "image/jpeg")}
            response = await self.request("POST", "/uploads", files=files, params={"type": "image"})

        # MAX возвращает token в разных форматах — берём первый подходящий
        if isinstance(response, dict):
            return (
                response.get("token")
                or response.get("image", {}).get("token")
                or response.get("payload", {}).get("token")
                or str(response.get("id", ""))
            )
        return str(response)

    async def download_image(self, url: str, destination: Path):
        """Скачивание изображения по URL во временный файл."""
        # ✅ Для скачивания тоже используем certifi
        async with httpx.AsyncClient(verify=certifi.where(), timeout=30.0) as client:
            response = await client.get(url)
            response.raise_for_status()
            destination.write_bytes(response.content)
            logger.info("Фотография сохранена: %s (%s байт)", destination, len(response.content))

    # ---------------------------------------------------------
    # УТИЛИТЫ
    # ---------------------------------------------------------

    def keyboard(self, buttons: list) -> dict:
        """Формирование inline-клавиатуры для MAX."""
        return {"type": "inline_keyboard", "payload": buttons}

    async def close(self):
        """Закрытие HTTP-клиента (вызывается при остановке приложения)."""
        await self.client.aclose()
