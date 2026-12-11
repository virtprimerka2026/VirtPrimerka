import asyncio
import base64
import os
import ssl

import aiohttp
import certifi
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
FASHN_API_KEY = os.getenv("FASHN_API_KEY")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

# Проверка размеров выключена по умолчанию.
# Включим её только после настройки оплаты OpenAI API.
OPENAI_SIZE_CHECK_ENABLED = (
    os.getenv("OPENAI_SIZE_CHECK_ENABLED", "false").lower() == "true"
)

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")

if not BOT_TOKEN:
    raise ValueError("Не найден BOT_TOKEN в файле .env")

if not FASHN_API_KEY:
    raise ValueError("Не найден FASHN_API_KEY в файле .env")

FASHN_AGENT_URL = "https://api.fashn.ai/v1/agent/images"
OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"

MAX_FILE_SIZE = 10 * 1024 * 1024
MAX_PERSON_PHOTOS = 3
MAX_GARMENT_PHOTOS = 3

SSL_CONTEXT = ssl.create_default_context(
    cafile=certifi.where()
)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

@dp.message(CommandStart())
async def start_handler(message: Message):
    await message.answer(
        "Привет! 👋\n\n"
        "Добро пожаловать в «Виртуальную примерочную»!\n\n"
        "Загрузи от 1 до 3 своих фотографий "
        "и от 1 до 3 фотографий предметов одежды, "
        "обуви или аксессуаров.\n\n"
        "Для каждого твоего ракурса будет создан "
        "отдельный вариант образа."
    )

async def health_handler(request):
    return web.json_response({
        "status": "ok",
        "service": "VirtPrimerka",
        "engine": "FASHN Agent Images",
        "max_person_photos": MAX_PERSON_PHOTOS,
        "max_garment_photos": MAX_GARMENT_PHOTOS,
        "size_check_enabled": OPENAI_SIZE_CHECK_ENABLED
    })

async def read_image_field(field):
    content_type = (
        field.headers.get("Content-Type", "")
        .split(";")[0]
        .strip()
        .lower()
    )

    if content_type not in (
        "image/jpeg",
        "image/png",
        "image/webp"
    ):
        raise ValueError(
            "Поддерживаются только JPEG, PNG и WEBP"
        )

    data = await field.read(decode=False)

    if not data:
        raise ValueError("Загружен пустой файл")

    if len(data) > MAX_FILE_SIZE:
        raise ValueError(
            "Размер каждой фотографии — максимум 10 МБ"
        )

    encoded = base64.b64encode(data).decode("utf-8")

    return f"data:{content_type};base64,{encoded}"

def extract_output_images(result):
    output_images = []

    predictions = result.get("predictions", [])

    for prediction in predictions:
        if prediction.get("status") != "completed":
            continue

        results = prediction.get("results") or []

        if isinstance(results, list):
            output_images.extend(results)

    return output_images

async def generate_one_view(
    session,
    person_image,
    garment_images,
    view_number
):
    prompt = (
        "Create a realistic virtual try-on image. "
        "The first image is the person. "
        "The following images show the exact clothing items, "
        "shoes and accessories to put on that person. "
        "Use all provided items together as one complete outfit. "
        "Preserve the person's original identity, face, "
        "hairstyle, body shape, proportions, pose, "
        "camera angle and background. "
        "Do not change the person's viewing angle or pose. "
        "Change only the clothing and add the provided "
        "wearable items. "
        "Reproduce the reference products as faithfully "
        "as possible, including colors, cuts, materials, "
        "textures, logos, prints, text and small details. "
        "Do not invent, replace or alter brand logos or text. "
        "Keep the original composition and make the result "
        "photorealistic."
    )

    images = [person_image] + garment_images

    payload = {
        "prompt": prompt,
        "images": images,
        "resolution": "2k",
        "generation_mode": "quality"
    }

    headers = {
        "Authorization": f"Bearer {FASHN_API_KEY}",
        "Content-Type": "application/json"
    }

    async with session.post(
        FASHN_AGENT_URL,
        headers=headers,
        json=payload
    ) as response:

        result = await response.json(content_type=None)

        if response.status != 200:
            print(
                f"Ошибка FASHN для ракурса {view_number}:",
                result
            )

            return {
                "view": view_number,
                "success": False,
                "error": result
            }

    credits_used = result.get("credits_used", 0)
    output_images = extract_output_images(result)

    if not output_images:
        print(
            f"FASHN не вернул изображение "
            f"для ракурса {view_number}:",
            result
        )

        return {
            "view": view_number,
            "success": False,
            "credits_used": credits_used,
            "error": result.get("error", "Изображение не создано")
        }

    return {
        "view": view_number,
        "success": True,
        "image_url": output_images[0],
        "images": output_images,
        "credits_used": credits_used
    }

async def tryon_handler(request):
    try:
        reader = await request.multipart()

        person_images = []
        garment_images = []

        async for field in reader:

            if field.name not in ("person", "garment"):
                continue

            image_data = await read_image_field(field)

            if field.name == "person":
                person_images.append(image_data)

                if len(person_images) > MAX_PERSON_PHOTOS:
                    return web.json_response(
                        {
                            "error": "Можно загрузить максимум "
                                     "3 фотографии человека"
                        },
                        status=400
                    )

            elif field.name == "garment":
                garment_images.append(image_data)

                if len(garment_images) > MAX_GARMENT_PHOTOS:
                    return web.json_response(
                        {
                            "error": "Можно загрузить максимум "
                                     "3 фотографии предметов одежды"
                        },
                        status=400
                    )

        if not person_images:
            return web.json_response(
                {"error": "Загрузите хотя бы одну фотографию человека"},
                status=400
            )

        if not garment_images:
            return web.json_response(
                {"error": "Загрузите хотя бы один предмет одежды"},
                status=400
            )

        timeout = aiohttp.ClientTimeout(
            total=1800,
            connect=30,
            sock_connect=30,
            sock_read=1800
        )

        connector = aiohttp.TCPConnector(
            ssl=SSL_CONTEXT
        )

        generated_results = []
        failed_views = []
        total_credits = 0

        async with aiohttp.ClientSession(
            timeout=timeout,
            connector=connector
        ) as session:

            # Каждый ракурс обрабатывается отдельным запросом.
            # Запросы выполняются последовательно.

            for index, person_image in enumerate(
                person_images,
                start=1
            ):

                print(
                    f"Начинается генерация ракурса "
                    f"{index} из {len(person_images)}"
                )

                result = await generate_one_view(
                    session=session,
                    person_image=person_image,
                    garment_images=garment_images,
                    view_number=index
                )

                total_credits += result.get("credits_used", 0)

                if result.get("success"):
                    generated_results.append(result)
                else:
                    failed_views.append(result)

        if not generated_results:
            return web.json_response(
                {
                    "success": False,
                    "error": "Не удалось создать изображения",
                    "credits_used": total_credits,
                    "failed_views": failed_views
                },
                status=502
            )

        print(
            "Генерация завершена. "
            f"Успешно: {len(generated_results)}. "
            f"Ошибок: {len(failed_views)}. "
            f"Списано кредитов: {total_credits}"
        )

        return web.json_response({
            "success": True,
            "partial": len(failed_views) > 0,
            "generated_count": len(generated_results),
            "failed_count": len(failed_views),
            "images": generated_results,
            "failed_views": failed_views,
            "credits_used": total_credits
        })

    except ValueError as error:
        return web.json_response(
            {"error": str(error)},
            status=400
        )

    except Exception as error:
        print("Ошибка сервера:", repr(error))

        return web.json_response(
            {"error": "Внутренняя ошибка сервера"},
            status=500
        )

# --------------------------------------------------
# НОВАЯ ФУНКЦИЯ: ПРОВЕРКА РАЗМЕРА ПО ТАБЛИЦЕ
# --------------------------------------------------

async def size_check_handler(request):

    # Защита от случайных платных запросов.
    if not OPENAI_SIZE_CHECK_ENABLED:
        return web.json_response(
            {
                "success": False,
                "error": (
                    "Проверка размеров пока отключена. "
                    "Функция будет доступна после настройки оплаты."
                )
            },
            status=503
        )

    if not OPENAI_API_KEY:
        return web.json_response(
            {
                "success": False,
                "error": "Не найден OPENAI_API_KEY в файле .env"
            },
            status=503
        )

    try:
        reader = await request.multipart()

        measurements = {}
        chart_image = None

        allowed_measurements = {
            "gender": "Пол",
            "height": "Рост",
            "weight": "Вес",
            "chest": "Обхват груди",
            "waist": "Обхват талии",
            "hips": "Обхват бёдер",
            "shoulders": "Ширина плеч",
            "sleeve": "Длина рукава",
            "legLength": "Длина ноги от промежности до щиколотки",
            "footLength": "Длина стопы",
            "footWidth": "Ширина стопы",
            "category": "Категория товара",
            "fit": "Предпочитаемая посадка"
        }

        async for field in reader:

            if field.name == "sizeChart":
                chart_image = await read_image_field(field)

            elif field.name in allowed_measurements:
                value = (await field.text()).strip()

                if value:
                    measurements[allowed_measurements[field.name]] = value

        if not chart_image:
            return web.json_response(
                {"error": "Загрузите фотографию или скриншот таблицы размеров"},
                status=400
            )

        if not measurements:
            return web.json_response(
                {"error": "Заполните хотя бы одно поле с параметрами"},
                status=400
            )

        measurements_text = "\n".join(
            f"- {name}: {value}"
            for name, value in measurements.items()
        )

        prompt = f"""
Ты — помощник по подбору размера одежды, обуви и аксессуаров.

Твоя задача — внимательно прочитать приложенную таблицу размеров
и сравнить её с параметрами пользователя.

ПАРАМЕТРЫ ПОЛЬЗОВАТЕЛЯ:
{measurements_text}

ИНСТРУКЦИИ:

1. Сначала определи, к какой категории относится таблица:
одежда, обувь или другая категория.

2. Определи, что указано в таблице:
параметры тела человека или фактические размеры готового изделия.
Не путай эти два типа измерений.

3. Прочитай все доступные размеры, значения и единицы измерения.
Не придумывай нечитаемые или отсутствующие значения.

4. Сравни параметры пользователя с таблицей.
Учитывай только те измерения, которые действительно относятся
к выбранной категории товара.

5. Если таблица содержит размеры готового изделия,
учитывай, что одежда должна иметь необходимый запас на посадку.
Не сравнивай размеры готового изделия с параметрами тела
как будто это одно и то же.

6. Если информации недостаточно, таблица неразборчива
или невозможно уверенно определить тип измерений,
прямо сообщи об этом. Не угадывай.

7. Назови наиболее подходящий размер, если данных достаточно.
Если два размера подходят примерно одинаково, объясни разницу.

8. Не обещай идеальную посадку. На результат влияют крой,
материал, эластичность ткани и особенности конкретного бренда.

ФОРМАТ ОТВЕТА:

РЕКОМЕНДУЕМЫЙ РАЗМЕР:
Укажи размер или сообщи, что данных недостаточно.

АНАЛИЗ:
Объясни, какие параметры и значения таблицы ты сравнил.

ПОСАДКА:
Опиши, может ли вещь сидеть свободно, обычно или в обтяжку,
если это можно определить.

НАДЁЖНОСТЬ ОЦЕНКИ:
Высокая, средняя или низкая. Объясни почему.

Если таблица не позволяет сделать вывод, не называй размер
наугад. Ответ дай на русском языке, понятным пользователю.
"""

        payload = {
            "model": OPENAI_MODEL,
            "input": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": prompt
                        },
                        {
                            "type": "input_image",
                            "image_url": chart_image,
                            "detail": "high"
                        }
                    ]
                }
            ]
        }

        headers = {
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "Content-Type": "application/json"
        }

        timeout = aiohttp.ClientTimeout(
            total=120,
            connect=30
        )

        connector = aiohttp.TCPConnector(
            ssl=SSL_CONTEXT
        )

        async with aiohttp.ClientSession(
            timeout=timeout,
            connector=connector
        ) as session:

            async with session.post(
                OPENAI_RESPONSES_URL,
                headers=headers,
                json=payload
            ) as response:

                result = await response.json(content_type=None)

                if response.status != 200:
                    print("Ошибка OpenAI API:", result)

                    return web.json_response(
                        {
                            "success": False,
                            "error": (
                                "Не удалось выполнить анализ. "
                                "Проверьте настройки OpenAI API."
                            )
                        },
                        status=502
                    )

        # Извлекаем текст ответа из Responses API.
        answer_parts = []

        for item in result.get("output", []):
            if item.get("type") != "message":
                continue

            for content in item.get("content", []):
                if content.get("type") == "output_text":
                    answer_parts.append(content.get("text", ""))

        answer = "\n".join(answer_parts).strip()

        if not answer:
            print("OpenAI вернул пустой ответ:", result)

            return web.json_response(
                {
                    "success": False,
                    "error": "Не удалось получить результат анализа."
                },
                status=502
            )

        return web.json_response({
            "success": True,
            "analysis": answer
        })

    except ValueError as error:
        return web.json_response(
            {"error": str(error)},
            status=400
        )

    except Exception as error:
        print("Ошибка проверки размера:", repr(error))

        return web.json_response(
            {"error": "Внутренняя ошибка при проверке размера"},
            status=500
        )

@web.middleware
async def cors_middleware(request, handler):

    if request.method == "OPTIONS":
        response = web.Response()
    else:
        response = await handler(request)

    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = (
        "POST, GET, OPTIONS"
    )
    response.headers["Access-Control-Allow-Headers"] = (
        "Content-Type"
    )

    return response

async def start_web_server():
    app = web.Application(
        middlewares=[cors_middleware],
        client_max_size=65 * 1024 * 1024
    )

    app.router.add_get(
        "/api/health",
        health_handler
    )

    app.router.add_post(
        "/api/tryon",
        tryon_handler
    )

    app.router.add_post(
        "/api/size-check",
        size_check_handler
    )

    app.router.add_options(
        "/api/size-check",
        size_check_handler
    )

    runner = web.AppRunner(app)
    await runner.setup()

    site = web.TCPSite(
        runner,
        "0.0.0.0",
        8001
    )

    await site.start()

    print("API-сервер запущен: http://localhost:8001")
    print(
        "Проверка размеров:",
        "ВКЛЮЧЕНА" if OPENAI_SIZE_CHECK_ENABLED else "ВЫКЛЮЧЕНА"
    )

async def main():
    print("Telegram-бот запускается...")

    await asyncio.gather(
        dp.start_polling(bot),
        start_web_server()
    )

if __name__ == "__main__":
    asyncio.run(main())