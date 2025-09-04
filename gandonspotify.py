import asyncio
import os
import yt_dlp
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import Message
import spotipy
from spotipy.oauth2 import SpotifyOAuth
import re
import time
import requests
from requests.auth import HTTPBasicAuth
import asyncio


# ===== CONFIG =====
TELEGRAM_TOKEN = "7059340405:AAEAtccOZHqTDyITnTJXbhyvUxDZE3RLCNA"
SPOTIFY_CLIENT_ID = "591be9681252404da6d6955ef54a19c4"
SPOTIFY_CLIENT_SECRET = "131589d524df4c4ba947341639e7aba0"
SPOTIFY_REDIRECT_URI = "http://localhost:8888/callback"

# ===== INIT =====
bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()

sp = spotipy.Spotify(auth_manager=SpotifyOAuth(
    client_id=SPOTIFY_CLIENT_ID,
    client_secret=SPOTIFY_CLIENT_SECRET,
    redirect_uri=SPOTIFY_REDIRECT_URI,
    scope="playlist-read-private"
))

playlist_state = set()
os.makedirs("downloads", exist_ok=True)

# ===== HELPERS для Spotify (Client Credentials) =====
def spotify_get_client_token(client_id: str, client_secret: str, timeout_sec: int = 10) -> str:
    """Получить access_token через Client Credentials. Бросает исключение при ошибке."""
    if not client_id or not client_secret:
        raise RuntimeError("Не заданы SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET")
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
    # spotify uri
    m = re.search(r"spotify:playlist:([A-Za-z0-9]+)", playlist_str)
    if m:
        return m.group(1)
    # https url
    m = re.search(r"open\.spotify\.com\/playlist\/([A-Za-z0-9]+)", playlist_str)
    if m:
        return m.group(1)
    # bare id
    if re.fullmatch(r"[A-Za-z0-9]+", playlist_str):
        return playlist_str
    return ""

def spotify_fetch_playlist_tracks(access_token: str, playlist_id: str, timeout_sec: int = 10) -> list:
    """
    Скачивает все треки плейлиста (пагинация).
    Возвращает список строк "Artist - Track".
    Может бросить RuntimeError при ошибках.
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
        # next page?
        if not j.get("next"):
            break
        # next uses full URL, so replace base and params properly
        base = j["next"]
        params = None
    return tracks

# ===== ASYNC WRAPPERS (чтобы не блокировать) =====
async def get_playlist_tracks_async(playlist_input: str):
    """Асинхронный wrapper: вытаскивает id, получает токен и возвращает список треков."""
    playlist_id = extract_playlist_id(playlist_input)
    if not playlist_id:
        raise RuntimeError("Невалидный playlist URL/ID. Пример: https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")

    # получить токен (в отдельном потоке)
    access_token = await asyncio.to_thread(spotify_get_client_token, SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET)
    # получить треки (в отдельном потоке)
    tracks = await asyncio.to_thread(spotify_fetch_playlist_tracks, access_token, playlist_id)
    return tracks
# ===== helpers =====
def download_audio_sync(query: str) -> tuple:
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
    """
    Безопасно извлекает аргументы команды из message.
    Работает, если message.text содержит "/cmd arg1 arg2..." или " /cmd@bot arg".
    """
    text = message.text or ""
    # Убираем упоминание бота в команде, если есть (например /sync@MyBot url)
    # Разделяем по пробелу и возвращаем всё после первого слова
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
        # отправляем аудио безопасно через context manager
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
        # даём общий таймаут (например 30 секунд) для всей операции
        tracks = await asyncio.wait_for(get_playlist_tracks_async(args), timeout=30.0)
    except asyncio.TimeoutError:
        await message.reply("⏱️ Превышено время ожидания от Spotify. Проверь соединение и попробуй снова.")
        return
    except Exception as e:
        # более информативные ошибки от helper'ов
        await message.reply(f"⚠️ Не удалось получить плейлист: {e}")
        return

    new_tracks = set(tracks)
    to_add = new_tracks - playlist_state
    to_remove = playlist_state - new_tracks

    # Сообщаем об удалениях
    for t in to_remove:
        await message.reply(f"❌ Удалён из плейлиста: {t}")

    # Добавляем: скачиваем и отправляем (используй свой download_audio)
    for t in to_add:
        await message.reply(f"⏳ Добавляю: {t}")
        file_path = None
        try:
            file_path, title = await download_audio(t)  # твой существующий helper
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



# ===== RUN =====
async def main():
    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
