# 停车费自动提醒

打开网页，点一下按钮，日历里自动加好 2 条提醒。

## 使用方法

1. iPhone 打开 `index.html`（可以放 iCloud 或 GitHub Pages）
2. 点 **"开始停车"** → 自动下载 `.ics` 文件
3. 点下载的文件 → 日历 App 弹出 → **"添加全部"**

完。提醒会在 3 小时 45 分和 7 小时 45 分后弹出。

## 添加主屏幕（可选）

Safari 打开 → 分享 → 「添加到主屏幕」→ 以后和 App 一样一键打开。

## 备选：命令行生成

```bash
cd companion
python3 generate_ics.py
# → parking_reminders.ics，AirDrop 到手机
```
