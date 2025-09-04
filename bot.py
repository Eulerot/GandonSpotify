# gandonspotify.py
import os
import re
import asyncio
import requests
from requests.auth import HTTPBasicAuth
import yt_dlp
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.filters import Command
from aiogram.types import Message

# ===== CONFIG (берём из env) =====
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
SPOTIFY_CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID")
SPOTIFY_CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET")

if not TELEGRAM_TOKEN:
    raise RuntimeError("TELEGRAM_TOKEN не задан в переменных окружения.")
if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
    raise RuntimeError("SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET не заданы в переменных окружения.")

# ===== INIT =====
bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()

playlist_state = set()
os.makedirs("downloads", exist_ok=True)


# ===== Spotify (Client Credentials helpers) =====
def spotify_get_client_token(client_id: str, client_secret: str, timeout_sec: int = 10) -> str:
    """Получить access_token через Client Credentials. Бросает исключение при ошибке."""
    url = "https://accounts.spotify.com/api/token"
    data = {"grant_type": "client_credentials"}
    auth = HTTPBasicAuth(client_id, client_secret)
    resp = requests.post(url, data=data, auth=auth, timeout=timeout_sec)
    if resp.status_code != 200:
        raise RuntimeError(f"Spotify token error {resp.status_code}: {resp.text}")
    return resp.json()["access_token"]


def extract_playlist_id(playlist_str: str) -> str:
    """
    Поддерживает:
    - https://open.spotify.com/playlist/{id}
    - spotify:playlist:{id}
    - просто {id}
    """
    if not playlist_str:
        return ""
    playlist_str = playlist_str.strip()
    m = re.search(r"spotify:playlist:([A-Za-z0-9]+)", playlist_str)
    if m:
        return m.group(1)
    m = re.search(r"open\.spotify\.com\/playlist\/([A-Za-z0-9]+)", playlist_str)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9]+", playlist_str):
        return playlist_str
    return ""


def spotify_fetch_playlist_tracks(access_token: str, playlist_id: str, timeout_sec: int = 10) -> list:
    """
    Скачивает все треки плейлиста (пагинация).
    Возвращает список строк "Artist - Track".
    """
    headers = {"Authorization": f"Bearer {access_token}"}
    base = f"https://api.spotify.com/v1/playlists/{playlist_id}/tracks"
    params = {"limit": 100, "offset": 0, "fields": "items(track(name,artists(name))),next"}
    tracks = []
    while True:
        resp = requests.get(base, headers=headers, params=params, timeout=timeout_sec)
        if resp.status_code == 401:
            raise RuntimeError("Unauthorized: токен недействителен или истёк (возможно плейлист приватный).")
        if resp.status_code != 200:
            raise RuntimeError(f"Ошибка Spotify API {resp.status_code}: {resp.text}")
        j = resp.json()
        for item in j.get("items", []):
            track = item.get("track")
            if not track:
                continue
            artists = track.get("artists", [])
            artist_name = artists[0]["name"] if artists else "Unknown"
            tracks.append(f"{artist_name} - {track.get('name')}")
        if not j.get("next"):
            break
        base = j["next"]
        params = None
    return tracks


async def get_playlist_tracks_async(playlist_input: str):
    """Асинхронный wrapper: вытаскивает id, получает токен и возвращает список треков."""
    playlist_id = extract_playlist_id(playlist_input)
    if not playlist_id:
        raise RuntimeError("Невалидный playlist URL/ID. Пример: https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")

    access_token = await asyncio.to_thread(spotify_get_client_token, SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET)
    tracks = await asyncio.to_thread(spotify_fetch_playlist_tracks, access_token, playlist_id)
    return tracks


# ===== yt-dlp helpers =====
def download_audio_sync(query: str) -> tuple:
    """
    Скачивает первый результат ytsearch и конвертирует в mp3.
    Возвращает (mp3_path, title).
    """
    ydl_opts = {
        "format": "bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "outtmpl": "downloads/%(title)s.%(ext)s",
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }],
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"ytsearch:{query}", download=True)
        entry = info["entries"][0]
        prepared = ydl.prepare_filename(entry)
        base = os.path.splitext(prepared)[0]
        mp3_path = base + ".mp3"
        title = entry.get("title") or query
        return mp3_path, title


async def download_audio(query: str) -> tuple:
    return await asyncio.to_thread(download_audio_sync, query)


def extract_args_from_message(message: Message) -> str:
    text = message.text or ""
    parts = text.split(maxsplit=1)
    if len(parts) <= 1:
        return ""
    return parts[1].strip()


# ===== HANDLERS =====
@dp.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "Привет! Я бот для переноса треков 🎶\n\n"
        "/search <название> – найти и скачать трек (через YouTube)\n"
        "/sync <spotify_playlist_url> – синхронизировать плейлист (скачивает новые треки)\n"
        "/import <строки с Artist - Title> – импорт списка вручную\n"
    )


@dp.message(Command("search"))
async def cmd_search(message: Message):
    query = extract_args_from_message(message)
    if not query:
        await message.reply("Напиши название: /search Imagine Dragons Believer")
        return

    await message.reply("⏳ Ищу и качаю трек...")
    file_path = None
    try:
        file_path, title = await download_audio(query)
        with open(file_path, "rb") as f:
            await message.reply_audio(audio=f, title=title)
    except Exception as e:
        await message.reply(f"⚠️ Ошибка при загрузке: {e}")
    finally:
        if file_path and os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass


@dp.message(Command("sync"))
async def cmd_sync(message: Message):
    global playlist_state
    args = extract_args_from_message(message)
    if not args:
        await message.reply("Пример: /sync https://open.spotify.com/playlist/XXXXXXXX")
        return

    await message.reply("⏳ Получаю данные плейлиста из Spotify...")

    try:
        tracks = await asyncio.wait_for(get_playlist_tracks_async(args), timeout=60.0)
    except asyncio.TimeoutError:
        await message.reply("⏱️ Превышено время ожидания от Spotify. Проверь соединение и попробуй снова.")
        return
    except Exception as e:
        await message.reply(f"⚠️ Не удалось получить плейлист: {e}")
        return

    new_tracks = set(tracks)
    to_add = new_tracks - playlist_state
    to_remove = playlist_state - new_tracks

    for t in to_remove:
        await message.reply(f"❌ Удалён из плейлиста: {t}")

    for t in to_add:
        await message.reply(f"⏳ Добавляю: {t}")
        file_path = None
        try:
            file_path, title = await download_audio(t)
            with open(file_path, "rb") as f:
                await message.reply_audio(audio=f, title=title)
        except Exception as e:
            await message.reply(f"⚠️ Не удалось скачать {t}: {e}")
        finally:
            if file_path and os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except Exception:
                    pass

    playlist_state = new_tracks
    await message.reply("✅ Синхронизация завершена.")


@dp.message(Command("import"))
async def cmd_import(message: Message):
    """
    /import
    Artist1 - Track1
    Artist2 - Track2
    """
    global playlist_state
    data = extract_args_from_message(message)
    if not data:
        await message.reply("Пришли список треков после команды. Пример:\n/import Imagine Dragons - Believer\nColdplay - Yellow")
        return

    lines = [line.strip() for line in data.splitlines() if line.strip()]
    if not lines:
        await message.reply("Не нашлось треков в тексте. Убедись, что каждая строка в формате 'Artist - Title'.")
        return

    new_tracks = set(lines)
    to_add = new_tracks - playlist_state
    to_remove = playlist_state - new_tracks

    for t in to_remove:
        await message.reply(f"❌ Удалён: {t}")

    for t in to_add:
        await message.reply(f"⏳ Добавляю: {t}")
        file_path = None
        try:
            file_path, title = await download_audio(t)
            with open(file_path, "rb") as f:
                await message.reply_audio(audio=f, title=title)
        except Exception as e:
            await message.reply(f"⚠️ Не удалось скачать {t}: {e}")
        finally:
            if file_path and os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except Exception:
                    pass

    playlist_state = new_tracks
    await message.reply("✅ Импорт завершён.")


# ===== RUN (обновлённый main: запускаем веб health + polling) =====
async def start_webserver():
    port = int(os.environ.get("PORT", "8080"))  # Render задаёт PORT автоматически
    async def handle_health(request):
        return web.Response(text="OK")
    app = web.Application()
    app.router.add_get("/health", handle_health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    # сервер будет работать в фоне (не блокирует event loop)
    return runner

async def main():
    web_runner = await start_webserver()
    try:
        # запускаем polling — он блокирует, поэтому просто ждём его завершения
        await dp.start_polling(bot)
    finally:
        # чистим web runner при выходе
        await web_runner.cleanup()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())

