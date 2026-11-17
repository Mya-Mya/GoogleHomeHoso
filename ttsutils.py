from io import BytesIO
import base64
import subprocess

from gtts import gTTS


def _atempo_chain(speed: float) -> str:
    filters = []
    remaining = speed
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        filters.append("atempo=0.5")
        remaining /= 0.5
    filters.append(f"atempo={remaining:.6f}")
    return ",".join(filters)


def text_to_speech_bytes(text: str, speed: float = 1.0) -> bytes:
    if speed <= 0:
        raise ValueError("speed must be positive")

    buf = BytesIO()
    gTTS(text=text, lang="ja", slow=False).write_to_fp(buf)
    audio = buf.getvalue()

    if speed == 1.0:
        return audio

    result = subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-filter:a",
            _atempo_chain(speed),
            "-f",
            "mp3",
            "pipe:1",
        ],
        input=audio,
        capture_output=True,
        check=True,
    )
    return result.stdout


def text_to_data_url(text: str) -> str:
    """
    Outputs data:audio/mpeg;base64,... formed audio.
    """
    audio_data = text_to_speech_bytes(text)
    return "data:audio/mpeg;base64," + base64.b64encode(audio_data).decode()


if __name__ == "__main__":
    from argparse import ArgumentParser
    from pathlib import Path

    parser = ArgumentParser("TTS")
    parser.add_argument("text", help="Transcript to read")
    parser.add_argument(
        "-s", "--speed", type=float, help="Speed (default: 1.0)", default=1.0
    )
    parser.add_argument(
        "-o",
        "--output",
        type=str,
        help="Output filename (default: out.wav)",
        default="./out.wav",
    )
    args = parser.parse_args()
    audio = text_to_speech_bytes(args.text, args.speed)
    Path(args.output).write_bytes(audio)
