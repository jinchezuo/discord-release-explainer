import json
import os
import time
import urllib.error
import urllib.request

BOT_TOKEN = os.environ["DISCORD_BOT_TOKEN"].strip()
CHANNEL_ID = os.environ["OFFICIAL_CHANNEL_ID"].strip()
DEEPSEEK_API_KEY = os.environ["DEEPSEEK_API_KEY"].strip()
STATE_FILE = "seen_messages.json"
DISCORD_API_BASE = "https://discord.com/api/v10"
USER_AGENT = "DiscordReleaseExplainer (https://github.com, 1.0)"


def load_seen():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return dict.fromkeys(json.load(f))
    return {}


def save_seen(seen):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(list(seen)[-500:], f, indent=2, ensure_ascii=False)


def discord_request(path, method="GET", payload=None):
    url = f"{DISCORD_API_BASE}{path}"
    headers = {
        "Authorization": f"Bot {BOT_TOKEN}",
        "User-Agent": USER_AGENT,
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def extract_full_text(msg):
    parts = []
    content = (msg.get("content") or "").strip()
    if content:
        parts.append(content)

    for emb in msg.get("embeds") or []:
        title = (emb.get("title") or "").strip()
        desc = (emb.get("description") or "").strip()
        if title:
            parts.append(f"【卡片标题】{title}")
        if desc:
            parts.append(desc)
        for field in emb.get("fields") or []:
            fname = (field.get("name") or "").strip()
            fval = (field.get("value") or "").strip()
            if fname or fval:
                parts.append(f"{fname}: {fval}" if fname else fval)

    if not parts:
        for snap in msg.get("message_snapshots") or []:
            snap_msg = snap.get("message") or {}
            snap_text = extract_full_text(snap_msg)
            if snap_text:
                parts.append(snap_text)

    return "\n".join(parts).strip()


def generate_chinese_explanation(raw_text):
    prompt = (
        "你是一位资深 AI 与开源技术顾问。以下是某官方频道发布的最新更新或公告原文，"
        "请用精炼、通俗、条理清晰的中文进行核心解读（总字数控制在 220 字以内，不要开场白）：\n"
        "1. **核心更新**：一句话点明发布了什么新版本/新功能/重要变动；\n"
        "2. **技术亮点与影响**：列出 2~3 个最值得关注的技术细节或对开发者的实际价值。\n\n"
        f"公告原文：\n{raw_text[:3000]}"
    )
    body = json.dumps(
        {
            "model": "deepseek-chat",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3,
            "max_tokens": 450,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        "https://api.deepseek.com/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        res_data = json.loads(resp.read().decode("utf-8"))
        return res_data["choices"][0]["message"]["content"].strip()


def main():
    seen = load_seen()
    me = discord_request("/users/@me")
    bot_id = me.get("id")

    messages = discord_request(f"/channels/{CHANNEL_ID}/messages?limit=15")
    messages.reverse()

    updated = False
    for msg in messages:
        msg_id = msg.get("id")
        if not msg_id or msg_id in seen:
            continue

        # 仅处理普通/跨服公告消息(0)与回复消息(19)，跳过关注频道提示等系统消息(如 type=12)
        if msg.get("type", 0) not in (0, 19):
            print(f"跳过系统消息 ID: {msg_id} (type={msg.get('type')})")
            seen[msg_id] = None
            updated = True
            continue

        author = msg.get("author") or {}
        if author.get("id") == bot_id:
            seen[msg_id] = None
            updated = True
            continue

        raw_text = extract_full_text(msg)
        if len(raw_text) < 15:
            seen[msg_id] = None
            updated = True
            continue

        try:
            explanation = generate_chinese_explanation(raw_text)
            reply_content = f"📖 **官方动态中文解读**\n{explanation}"[:1900]
            discord_request(
                f"/channels/{CHANNEL_ID}/messages",
                method="POST",
                payload={
                    "content": reply_content,
                    "message_reference": {"message_id": msg_id},
                },
            )
            print(f"已解读并回复消息 ID: {msg_id}")
            seen[msg_id] = None
            updated = True
            time.sleep(1.5)
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            print(f"处理消息 {msg_id} 失败: HTTP {e.code} {err_body}")
        except Exception as e:
            print(f"处理消息 {msg_id} 失败: {e}")

    if updated:
        save_seen(seen)
    else:
        print("暂无新的官方公告需要解读。")


if __name__ == "__main__":
    main()
