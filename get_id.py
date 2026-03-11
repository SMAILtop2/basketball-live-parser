import asyncio
from aiogram import Bot

# Вставь сюда токен, который дал BotFather
TOKEN = "8557022915:AAHaXncZE9M-ZQ3itAEhVqiGaITsj4UF8Ro"


async def main():
    bot = Bot(token=TOKEN)
    print("Скрипт запущен! Напиши любое новое сообщение в свой канал...")

    try:
        # Бесконечный цикл, ждем сообщения
        while True:
            updates = await bot.get_updates(offset=-1)  # Проверяем последние обновления

            for update in updates:
                # Если это сообщение в канале (channel_post)
                if update.channel_post:
                    print(f"\n✅ ПОЙМАЛ! ID ТВОЕГО КАНАЛА: {update.channel_post.chat.id}")
                    print(f"Название: {update.channel_post.chat.title}")
                    return

            await asyncio.sleep(1)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())