"""生成停车费提醒 .ics 日历文件，AirDrop 到 iPhone 导入日历。

用法:
    python3 generate_ics.py            # 默认 2 轮，提前 15 分钟
    python3 generate_ics.py 3 10       # 3 轮，提前 10 分钟
"""

import sys
from datetime import datetime, timedelta
from pathlib import Path

ICS_TEMPLATE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//ParkingFeeReminder//CN
CALSCALE:GREGORIAN
METHOD:PUBLISH
X-WR-CALNAME:停车费提醒
X-WR-TIMEZONE:Asia/Shanghai
{events}
END:VCALENDAR"""

EVENT_TEMPLATE = """BEGIN:VEVENT
DTSTART:{dtstart}
DTEND:{dtend}
SUMMARY:缴纳停车费
BEGIN:VALARM
TRIGGER:-PT0M
ACTION:DISPLAY
DESCRIPTION:停车费到期！打开微信小程序缴费
END:VALARM
END:VEVENT"""


def fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%S")


def generate(rounds: int = 2, advance_min: int = 15, interval_hours: int = 4) -> str:
    now = datetime.now()
    events = []

    for i in range(rounds):
        remind_time = now + timedelta(
            minutes=(i + 1) * interval_hours * 60 - advance_min
        )
        events.append(
            EVENT_TEMPLATE.format(
                dtstart=fmt_dt(remind_time),
                dtend=fmt_dt(remind_time + timedelta(minutes=15)),
            )
        )

    return ICS_TEMPLATE.format(events="\n".join(events))


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    advance = int(sys.argv[2]) if len(sys.argv) > 2 else 15
    interval = int(sys.argv[3]) if len(sys.argv) > 3 else 4

    out = Path("parking_reminders.ics")
    out.write_text(generate(rounds, advance, interval), encoding="utf-8")
    print(f"已生成: {out.absolute()}")
    print(f"{rounds} 条提醒，每 {interval} 小时一次，提前 {advance} 分钟")


if __name__ == "__main__":
    main()
