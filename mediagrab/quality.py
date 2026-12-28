"""Значения качества, общие для настроек и кнопок."""

from .errors import FileTooLarge

BEST_VIDEO = 0  # Без ограничения разрешения, в том числе выше 4K.
VIDEO_OPTIONS = (BEST_VIDEO, 2160, 1440, 1080, 720, 480, 360)


def video_quality_label(height: int) -> str:
    if height == BEST_VIDEO:
        return "Лучшее доступное"
    if height == 2160:
        return "2160p · 4K"
    return f"{height}p"


def stream_size(fmt: dict, *, estimates: bool) -> int:
    """После объединения нужен суммарный размер видео и отдельного звука."""
    streams = fmt.get("requested_formats") or [fmt]
    return sum(int(f.get("filesize") or (estimates and f.get("filesize_approx")) or 0)
               for f in streams)


def fit_selector(selector, limit: int, probe_size=None):
    """yt-dlp уже отсортировал форматы. Выбираем один комплект до начала передачи."""
    def select(ctx: dict):
        formats = ctx["formats"]
        audio = [f for f in formats if f.get("vcodec") == "none" and f.get("acodec") != "none"]
        smallest = None
        # Сначала учитываем и оценки. Если они завышены для всех форматов,
        # пробуем наиболее компактный вариант, не отвергнутый точным размером.
        uncertain = None
        for video in reversed(formats):
            if video.get("vcodec") == "none" or video.get("has_drm"):
                continue
            if probe_size and not stream_size(video, estimates=True):
                if size := probe_size(video):
                    video = {**video, "filesize": size}
            tracks = reversed(audio) if video.get("acodec") == "none" and audio else (None,)
            for track in tracks:
                pair = [video, track] if track is not None else [video]
                exact = sum(stream_size(f, estimates=False) for f in pair)
                if exact > limit:
                    smallest = min(smallest or exact, exact)
                    continue
                approx = sum(stream_size(f, estimates=True) for f in pair)
                if approx > limit and uncertain and approx >= uncertain[0]:
                    continue
                picks = list(selector({**ctx, "formats": pair}))
                if not picks:
                    continue
                if approx <= limit:
                    yield from picks
                    return
                uncertain = (approx, picks)
        if uncertain:
            yield from uncertain[1]
        elif smallest is not None:
            raise FileTooLarge(smallest, limit)
        else:
            yield from selector(ctx)

    return select
