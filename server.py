import argparse
import base64
import threading
import time
from pathlib import Path

from flask import Flask, render_template, jsonify, request, Response
from nanoid import generate as generate_nanoid

from googlehomes import GoogleHomePlayer, discover_devices
from ttsutils import create_tts_engine

AUDIO_CACHE_DIR = Path(__file__).parent / "audio_cache"
EXPIRE_SECONDS = 60  # 数秒で失効


def _ensure_storage_dir() -> None:
    AUDIO_CACHE_DIR.mkdir(exist_ok=True)


_tts_cache: dict[tuple[str, float, str], tuple[str, float]] = {}
_tts_cache_lock = threading.Lock()
REUSE_MARGIN_SECONDS = 10  # 失効間際のデータは再生中に消える恐れがあるので使い回さない


def get_cached_audio_id(key: tuple[str, float, str]) -> str | None:
    with _tts_cache_lock:
        entry = _tts_cache.get(key)
        if entry is None:
            return None
        audio_id, saved_at = entry
        path = _path_for(audio_id)
        fresh = time.monotonic() - saved_at < EXPIRE_SECONDS - REUSE_MARGIN_SECONDS
        if fresh and path is not None and path.exists():
            return audio_id
        del _tts_cache[key]
        return None


def save_audio(audio_bytes: bytes, cache_key: tuple[str, float, str] | None = None) -> str:
    _ensure_storage_dir()

    audio_id = generate_nanoid()
    path = _path_for(audio_id)
    assert path
    path.write_bytes(audio_bytes)

    if cache_key is not None:
        with _tts_cache_lock:
            _tts_cache[cache_key] = (audio_id, time.monotonic())

    timer = threading.Timer(EXPIRE_SECONDS, _delete_audio, args=(audio_id,))
    timer.daemon = True
    timer.start()

    return audio_id


def load_audio(audio_id: str) -> bytes | None:
    path = _path_for(audio_id)
    if path is None or not path.exists():
        return None
    return path.read_bytes()


def _delete_audio(audio_id: str) -> None:
    path = AUDIO_CACHE_DIR / f"{audio_id}.mp3"
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass


def _path_for(audio_id: str) -> Path | None:
    if not audio_id or any(not (c.isalnum() or c in "_-") for c in audio_id):
        return None
    return AUDIO_CACHE_DIR / f"{audio_id}.mp3"


googlehome_player: GoogleHomePlayer | None = None
server_address: str | None = None
server_port: int | None = None


def let_googlehome_play_audio(
    url: str | None = None,
    base64_data: str | None = None,
    audio_bytes: bytes | None = None,
    content_type: str = "audio/mpeg",
    volume: float | None = None,
    cache_key: tuple[str, float, str] | None = None,
    audio_id: str | None = None,
) -> tuple[bool, str]:
    assert googlehome_player, "Google Home player is not initiated."
    assert server_address and server_port, "Server address/port not set."

    # Decode base64 if provided
    if base64_data:
        try:
            audio_bytes = base64.b64decode(base64_data)
        except Exception as e:
            return False, str(e)

    # Generate URL from audio_bytes if available
    if audio_bytes or audio_id:
        try:
            if audio_id is None:
                assert audio_bytes
                audio_id = save_audio(audio_bytes, cache_key)
            url = f"http://{server_address}:{server_port}/api/audio/{audio_id}"
        except Exception as e:
            return False, str(e)

    # Play media if URL is available
    if url:
        return googlehome_player.play_media(
            url, content_type=content_type, volume=volume
        )

    return False, "Either url, base64_data, or audio_bytes is required."


app = Flask(__name__)


@app.route("/")
def index():
    return render_template(
        "index.html",
        googlehome_address=googlehome_player.address if googlehome_player else None,
        googlehome_port=googlehome_player.port if googlehome_player else None,
        server_address=server_address,
        server_port=server_port,
    )


@app.route("/api/speak", methods=["POST"])
def api_speak():
    data = request.get_json()
    text = data.get("text", "")
    if not text:
        return jsonify({"error": "The text is empty."}), 400

    volume = data.get("volume")
    if volume is not None:
        try:
            volume = float(volume)
            volume = max(0, min(0.5, volume))
        except ValueError, TypeError:
            volume = None

    speed = float(data.get("speed", "1.0"))
    voice = str(data.get("voice") or "").strip()

    try:
        cache_key = (text, speed, voice)
        audio_id = get_cached_audio_id(cache_key)
        audio_bytes = (
            None if audio_id else create_tts_engine(voice).synthesize(text, speed)
        )
        success, message = let_googlehome_play_audio(
            audio_bytes=audio_bytes,
            audio_id=audio_id,
            cache_key=cache_key,
            volume=volume,
        )
        if not success:
            return jsonify({"error": message}), 400

        return jsonify({"status": "Success"}), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/play", methods=["POST"])
def api_play():
    data = request.get_json()
    url = data.get("url")
    base64_data = data.get("base64")
    content_type = data.get("content_type", "audio/mpeg")

    volume = data.get("volume")
    if volume is not None:
        try:
            volume = float(volume)
            volume = max(0, min(0.5, volume))
        except ValueError, TypeError:
            volume = None

    if not url and not base64_data:
        return jsonify({"error": "Either url or base64 is required."}), 400

    try:
        success, message = let_googlehome_play_audio(
            url=url, base64_data=base64_data, content_type=content_type, volume=volume
        )
        if not success:
            return jsonify({"error": message}), 400
        return jsonify({"status": "Success"}), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/status", methods=["GET"])
def api_status():
    try:
        assert googlehome_player, "Google Home player is not initiated."
        mc_status = googlehome_player.get_media_controller_status()
        return jsonify({"playing": mc_status.player_state == "PLAYING"})
    except Exception as e:
        return jsonify({"error", str(e)}), 400


@app.route("/api/audio/<audio_id>", methods=["GET"])
def api_audio(audio_id: str):
    audio_bytes = load_audio(audio_id)
    if audio_bytes is None:
        return (
            jsonify({"error": f"The audio {audio_id} not found."}),
            404,
        )

    return Response(audio_bytes, mimetype="audio/mpeg")


@app.route("/api/devices", methods=["GET"])
def api_devices():
    try:
        devices = discover_devices(timeout=5)
        return jsonify({"devices": devices})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


def main():
    global googlehome_player, server_address, server_port

    parser = argparse.ArgumentParser(description="Google Home Hoso Server")
    parser.add_argument("--gh-address", help="Google Home address", required=True)
    parser.add_argument(
        "--gh-port",
        type=int,
        default=8009,
        help="Google Home port (Default: 8009)",
    )
    parser.add_argument(
        "--address",
        default="0.0.0.0",
        help="Server bind address (Default: 0.0.0.0)",
    )
    parser.add_argument(
        "--port", type=int, default=9000, help="Server port (Default: 9000)"
    )
    parser.add_argument(
        "--server-address",
        help="The server address as seen by the Google Home device",
        required=True,
    )

    args = parser.parse_args()
    server_address = args.server_address
    server_port = args.port

    googlehome_player = GoogleHomePlayer(address=args.gh_address, port=args.gh_port)

    print("Connecting Google Home device...", end=" ")
    success, message = googlehome_player.connect()
    if success:
        print("✅")
    else:
        print("❌", message)
        exit(-1)

    app.run(debug=False, host=args.address, port=args.port)


if __name__ == "__main__":
    main()
