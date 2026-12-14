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


def fetch_reply_chain_context(msg, max_depth=2):
    """向上回溯最多 max_depth 层被引用回复的消息，拼接完整上下文。"""
    chain = []
    curr = msg
    for _ in range(max_depth):
        if curr.get("type") != 19:
            break
        ref = curr.get("message_reference") or {}
        ref_msg_id = ref.get("message_id")
        ref_channel_id = ref.get("channel_id") or CHANNEL_ID
        if not ref_msg_id or ref_channel_id != CHANNEL_ID:
            break
        try:
            parent_msg = discord_request(
                f"/channels/{ref_channel_id}/messages/{ref_msg_id}"
            )
            parent_text = extract_full_text(parent_msg)
            if parent_text:
                author_name = (parent_msg.get("author") or {}).get("username", "未知")
                chain.append(f"[{author_name}]: {parent_text[:1500]}")
            curr = parent_msg
            time.sleep(0.5)
        except Exception as e:
            print(f"回溯引用消息 {ref_msg_id} 失败: {e}")
            break
    chain.reverse()
    return "\n---\n".join(chain)


def call_deepseek(prompt, max_tokens=500):
    body = json.dumps(
        {
            "model": "deepseek-chat",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3,
            "max_tokens": max_tokens,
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


def explain_announcement(raw_text):
    prompt = (
        "你是一位资深 AI 与开源技术顾问。以下是某官方频道发布的最新更新或公告原文，"
        "请用精炼、通俗、条理清晰的中文进行核心解读（总字数控制在 220 字以内，不要开场白）：\n"
        "1. **核心更新**：一句话点明发布了什么新版本/新功能/重要变动；\n"
        "2. **技术亮点与影响**：列出 2~3 个最值得关注的技术细节或对开发者的实际价值。\n\n"
        f"公告原文：\n{raw_text[:3000]}"
    )
    return call_deepseek(prompt, max_tokens=450)


def answer_followup_question(context_chain, question):
    prompt = (
        "你是一位资深 AI 与开源技术顾问。用户正在针对频道中的一条官方动态/技术解读进行追问。"
        "请结合下方的历史上下文，用专业、准确、直击要点的中文回答用户的问题（控制在 300 字以内，不要废话）：\n\n"
        f"【历史上下文】\n{context_chain}\n\n"
        f"【用户追问】\n{question[:1000]}"
    )
    return call_deepseek(prompt, max_tokens=600)


def main():
    seen = load_seen()
    me = discord_request("/users/@me")
    bot_id = me.get("id")

    messages = discord_request(f"/channels/{CHANNEL_ID}/messages?limit=20")
    messages.reverse()

    updated = False
    for msg in messages:
        msg_id = msg.get("id")
        if not msg_id or msg_id in seen:
            continue

        # 跳过非普通/非回复的系统消息（例如 type=12 频道关注提示）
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
        ref = msg.get("message_reference") or {}
        # 仅 type=19 且为频道内人类回复才视为追问（避免把带跨服 message_reference 的转发公告误判为追问）
        is_reply = (
            msg.get("type") == 19
            and not author.get("bot")
            and not msg.get("webhook_id")
            and bool(ref.get("message_id"))
        )
        is_webhook_announcement = msg.get("type") == 0 and bool(msg.get("webhook_id"))

        try:
            if is_reply and len(raw_text) >= 2:
                # 模式 A：用户点击 Reply 进行上下文追问
                context_chain = fetch_reply_chain_context(msg, max_depth=2)
                answer = answer_followup_question(context_chain, raw_text)
                reply_content = f"💡 **追问解答**\n{answer}"[:1900]
                discord_request(
                    f"/channels/{CHANNEL_ID}/messages",
                    method="POST",
                    payload={
                        "content": reply_content,
                        "message_reference": {"message_id": msg_id},
                    },
                )
                print(f"已回答追问消息 ID: {msg_id}")
                seen[msg_id] = None
                updated = True
                time.sleep(1.5)

            elif is_webhook_announcement and len(raw_text) >= 15:
                # 模式 B：跨服转发或 Webhook 推送的新官方公告
                explanation = explain_announcement(raw_text)
                reply_content = f"📖 **官方动态中文解读**\n{explanation}"[:1900]
                discord_request(
                    f"/channels/{CHANNEL_ID}/messages",
                    method="POST",
                    payload={
                        "content": reply_content,
                        "message_reference": {"message_id": msg_id},
                    },
                )
                print(f"已解读官方公告 ID: {msg_id}")
                seen[msg_id] = None
                updated = True
                time.sleep(1.5)

            else:
                # 普通未引用人类发言或过短消息，标记已读跳过，避免误触发
                seen[msg_id] = None
                updated = True

        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            print(f"处理消息 {msg_id} 失败: HTTP {e.code} {err_body}")
        except Exception as e:
            print(f"处理消息 {msg_id} 失败: {e}")

    if updated:
        save_seen(seen)
    else:
        print("暂无新的官方公告或追问需要处理。")


if __name__ == "__main__":
    main()
