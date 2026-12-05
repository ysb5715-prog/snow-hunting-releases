"""Format terminal session events and deliver away from control and Tk threads."""
import logging
from threading import Thread
from beta_preferences import notify

LOG = logging.getLogger("snow-alert")


def message(event):
    session, started, monotonic_start, reason, ended, monotonic_end = event
    def clock(value):
        return f"{'오전' if value.hour < 12 else '오후'} {value.hour % 12 or 12}:{value.minute:02}:{value.second:02}"
    seconds = max(0, int(monotonic_end - monotonic_start))
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    duration = (f"{hours}시간 " if hours else "") + f"{minutes}분 {seconds}초"
    cause = reason.split(" · ", 1)[0]
    return (f"🚨 설원 자동 사냥 종료\n\n종료 원인: {cause}\n상세 내용: {reason[:1000]}\n"
            f"사냥 시작: {clock(started)}\n종료 시각: {clock(ended)}\n총 작동 시간: {duration}\n\n"
            "자동 사냥이 종료되었습니다.\n프로그램에서 다시 시작해 주세요.")


def deliver(settings, text, completed, test=False):
    def run():
        try:
            notify(settings, text)
        except Exception as exc:
            # HTTP exception strings may contain the credential-bearing request URL.
            result = f"Discord {'테스트' if test else '종료 알림'} 전송 실패 ({type(exc).__name__})"
            LOG.warning("%s", result)
        else:
            result = f"Discord {'테스트' if test else '종료 알림'} 전송 성공"
            LOG.info("%s", result)
        completed.put(result)
    Thread(target=run, name="discord-alert", daemon=True).start()
