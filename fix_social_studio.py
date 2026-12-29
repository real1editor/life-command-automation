#!/usr/bin/env python3
"""Fix the social_draft_studio.py draft_from_signal function."""

with open('scripts/social_draft_studio.py', 'r') as f:
    lines = f.readlines()

func_start = 293  # 0-indexed: line 294
func_end = 450    # exclusive

# New function: draft_from_signal
new_function = """def draft_from_signal(signal: dict[str, str], track: str, tone: str, ref: str) -> dict[str, str]:
    kind = _classify_signal_kind(signal)
    topic = clean(signal.get("text") or "small shipped step", 180)
    link = ref or (signal.get("url") or "")

    # ------------------------------------------------------------------
    # Monetization / income-gigs copy takes priority over the generic domain
    # angle when the signal kind is income_gigs or monetization.
    # ------------------------------------------------------------------
    if kind in (SIGNAL_KIND_INCOME_GIGS, SIGNAL_KIND_MONETIZATION):
        # Generate platform-native copy for each target.
        # LinkedIn: technical consulting / productization framing (never hype).
        li_topic = (
            "Technical consulting & system productization opportunity"
            if kind == SIGNAL_KIND_INCOME_GIGS
            else "Grounded physical business / operator idea"
        )
        li = (
            f"{li_topic}: {_TECH_CONSULTING_FRAMING}\\n\\n"
            f"Frame gig/remote-work signals as engineering consulting or "
            f"system productization—focus on measurable outcomes, not hype.\\n\\n"
            f"Hashtags: #engineering #consulting #productized"
        )

        # Threads: conversational multi-line with crisp hooks.
        threads = _monetization_copy(topic, "threads")

        # X: punchy single-idea hook, zero raw markdown.
        x = _monetization_copy(topic, "x")

        # Telegram: concise builder-first takeaway.
        tg = (
            f"{topic}: {_FREELANCE_REMOTE_FRAMING}\\n"
            f"Proof / source: {link or 'tracked build note'}"
        )

        # Facebook: grounded physical business/operator ideas.
        facebook = _monetization_copy(topic, "facebook")

        # YouTube Shorts hook/outline still use the generic domain angle.
        angle = domain_angle(track, topic)
        link_line = f"\\nReference: {link}" if link else ""
        inline_link = f" {link}" if link else ""
        video_pillars = routing.platform_emphasis("tiktok")
        shorts_hook = f"{topic}: the practical takeaway from building this capability."
        shorts_outline = (
            f"0-2s hook: {topic} | 2-20s: 3 concrete takeaways grounded in this public tech update "
            f"| 20-30s: one next step and follow CTA."
        )
        long_hook = f"{topic} - a practical {track} explainer from the skill journey."
        long_outline = (
            f"1) Context: {topic}\\n"
            f"2) How this capability was built for {track} work\\n"
            f"3) Practical walkthrough and example\\n"
            f"4) Next step + CTA"
        )

        ig = (
            f"{topic}\\n{angle['short_takeaway']} Carousel snapshot + accessible breakdown "
            f"({video_pillars}).{inline_link} #buildinpublic"
        )

        return {
            "LinkedIn Draft": li,
            "X Draft": x,
            "Threads Draft": threads,
            "IG_TikTok Caption": ig,
            "TikTok Caption": ig,
            "Instagram Caption": ig,
            "Facebook Caption": facebook,
            "Telegram Text": tg,
            "YouTube Shorts Hook": _safe("youtube_shorts", shorts_hook),
            "YouTube Shorts Outline": _safe("youtube_shorts", shorts_outline),
            "YouTube Long-Form Hook": _safe("youtube_long", long_hook),
            "YouTube Long-Form Outline": _safe("youtube_long", long_outline),
        }

    # ------------------------------------------------------------------
    # Generic (engineering) signal path – unchanged behaviour below.
    # ------------------------------------------------------------------
    angle = domain_angle(track, topic)
    link_line = f"\\nReference: {link}" if link else ""
    inline_link = f" {link}" if link else ""
    linkedin_pillars = routing.platform_emphasis("linkedin")
    video_pillars = routing.platform_emphasis("tiktok")
    visual_pillars = routing.platform_emphasis("instagram")

    # Telegram (@as_hakimo): concise, builder-first technical takeaway + proof/link,
    # at most 1 restrained emoji from the approved set.
    tg = (
        f"{angle['emoji']} {topic}\\n"
        f"Builder takeaway: {angle['telegram_takeaway']}\\n"
        f"Proof / source: {link or 'tracked build note'}"
    )

    # LinkedIn: hook -> engineering context/constraint -> concrete takeaway + hashtags.
    li = (
        f"{topic}: what changes when you look at the engineering constraint instead of the headline.\\n\\n"
        f"In {angle['domain']} work, the hard part is rarely the feature itself - it is keeping "
        f"{angle['constraint']} predictable as the system grows. I treat {topic} as a signal to "
        f"check one narrow slice of that problem before widening scope, with a lens on "
        f"{linkedin_pillars}.\\n\\n"
        f"Concrete takeaway: {angle['takeaway']} That gives a reviewable artifact instead of a "
        f"claim, and makes the next failure easier to reproduce. What would you verify first in "
        f"your own stack?{link_line}\\n"
        f"{angle['hashtags']}"
    )

    x_line = f"{topic}: {angle['x_insight']}"
    threads_line = f"{topic} - {angle['threads_insight']}"
    x = (x_line[: 255 - len(inline_link)] if len(x_line) + len(inline_link) >= 260 else x_line) + inline_link
    threads = (threads_line[: 255 - len(inline_link)] if len(threads_line) + len(inline_link) >= 260 else threads_line) + inline_link
    ig = (
        f"{topic}\\n{angle['short_takeaway']} Carousel snapshot + accessible breakdown "
        f"({visual_pillars}).{inline_link} #buildinpublic"
    )
    facebook = (
        f"{topic}\\n{angle['short_takeaway']} Community tech breakdown with a visual snapshot."
        f"{inline_link} #buildinpublic"
    )
    tiktok = (
        f"Skill journey: {topic}\\n{angle['short_takeaway']} How I built this capability - "
        f"quick explainer ({video_pillars}).{inline_link} #buildinpublic"
    )
    shorts_hook = f"{topic}: the practical takeaway from building this capability."
    shorts_outline = (
        f"0-2s hook: {topic} | 2-20s: 3 concrete takeaways grounded in this public tech update "
        f"| 20-30s: one next step and follow CTA."
    )
    long_hook = f"{topic} - a practical {track} explainer from the skill journey."
    long_outline = (
        f"1) Context: {topic}\\n"
        f"2) How this capability was built for {track} work\\n"
        f"3) Practical walkthrough and example\\n"
        f"4) Next step + CTA"
    )

    def _safe(target: str, value: str) -> str:
        profile = routing.platform_format_channel(target, "buffer_draft")
        return format_for_channel(safety.sanitize_post_text(value, reject_code=True), profile)

    return {
        "LinkedIn Draft": _safe("linkedin", li),
        "X Draft": _safe("x", x),
        "Threads Draft": _safe("threads", threads),
        "IG_TikTok Caption": _safe("tiktok", ig),
        "TikTok Caption": _safe("tiktok", tiktok),
        "Instagram Caption": _safe("instagram", ig),
        "Facebook Caption": _safe("facebook", facebook),
        "Telegram Text": _safe("telegram_ai_post", tg),
        "YouTube Shorts Hook": _safe("youtube_shorts", shorts_hook),
        "YouTube Shorts Outline": _safe("youtube_shorts", shorts_outline),
        "YouTube Long-Form Hook": _safe("youtube_long", long_hook),
        "YouTube Long-Form Outline": _safe("youtube_long", long_outline),
    }
"""

# Replace the function
new_lines = lines[:func_start] + [new_function] + lines[func_end:]

with open('scripts/social_draft_studio.py', 'w') as f:
    f.writelines(new_lines)

print('Function replaced successfully')
print('New file has', len(new_lines), 'lines')