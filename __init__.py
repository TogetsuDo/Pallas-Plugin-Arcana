import asyncio
import json
from datetime import datetime
from pathlib import Path
from random import randint
from time import perf_counter

from nonebot import get_driver, logger, on_message
from nonebot.adapters import Bot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule
from nonebot.typing import T_State

from pallas.api.commands import (
    command_limit_list,
    command_limit_row,
    event_targets_self,
)
from pallas.api.logging import format_plugin_event, register_plugin_startup_ready
from pallas.api.metadata import (
    PLUGIN_EXTRA_VERSION,
    PLUGIN_HOMEPAGE,
    PLUGIN_MENU_TEMPLATE,
    SCENE_GROUP,
    join_usage,
    usage_line,
)
from pallas.api.paths import plugin_data_dir
from pallas.api.perm import group_message_permission_for_command
from pallas.api.platform import llm_command_tool_row

PLUGIN_DIR = Path(__file__).resolve().parent
ARCANA_JSON = PLUGIN_DIR / "arcana.json"
LEGACY_CACHE_JSON = PLUGIN_DIR / "cache.json"
CACHE_JSON = plugin_data_dir("arcana") / "cache.json"

lock = asyncio.Lock()
driver = get_driver()

__plugin_meta__ = PluginMetadata(
    name="塔罗牌",
    description="群内每日抽一张大阿卡纳塔罗牌，附带正逆位解读。",
    usage=join_usage(
        usage_line("牛牛塔罗牌", "抽取今日塔罗牌（每人每日一次）"),
        usage_line("@牛牛 塔罗牌", "同上"),
    ),
    type="application",
    homepage=PLUGIN_HOMEPAGE,
    supported_adapters={"~onebot.v11"},
    extra={
        "help_tag": "fun",
        "version": PLUGIN_EXTRA_VERSION,
        "menu_template": PLUGIN_MENU_TEMPLATE,
        "command_permissions": [
            {"id": "arcana.draw", "label": "牛牛塔罗牌", "default": "everyone"},
        ],
        "command_limits": command_limit_list(command_limit_row("arcana.draw", 1)),
        "llm_tools": [
            llm_command_tool_row(
                name="arcana.draw",
                command_id="arcana.draw",
                description="抽取今日塔罗牌。用户要塔罗、占卜、抽牌时使用。",
                parameters={"type": "object", "properties": {}},
                command_template="牛牛塔罗牌",
            ),
        ],
        "menu_data": [
            {
                "func": "塔罗牌",
                "trigger_method": "on_message",
                "trigger_scene": SCENE_GROUP,
                "trigger_condition": "牛牛塔罗牌 / @牛牛 塔罗牌",
                "command_permission": "arcana.draw",
                "brief_des": "抽取今日塔罗牌",
                "detail_des": "随机抽取一张大阿卡纳牌并展示正逆位解读；同一用户每日结果固定，次日刷新。",
            },
        ],
    },
)


class Arcana:
    _arcana_cards: dict | None = None
    _arcana_cache: dict | None = None

    @classmethod
    def get_arcana_cards(cls) -> dict:
        if cls._arcana_cards is None:
            cls._arcana_cards = json.loads(ARCANA_JSON.read_text(encoding="utf-8"))
        return cls._arcana_cards

    @classmethod
    def get_arcana_cache(cls) -> dict:
        if not CACHE_JSON.exists() and LEGACY_CACHE_JSON.exists():
            CACHE_JSON.write_text(
                LEGACY_CACHE_JSON.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
        if not CACHE_JSON.exists():
            CACHE_JSON.write_text("{}", encoding="utf-8")
        if cls._arcana_cache is None:
            cls._arcana_cache = json.loads(CACHE_JSON.read_text(encoding="utf-8"))
        return cls._arcana_cache

    @classmethod
    def update_arcana_cache(cls, userid: str, result: dict) -> None:
        if cls._arcana_cache is None:
            cls.get_arcana_cache()
        cls._arcana_cache[userid] = {
            "time": datetime.now().date().isoformat(),
            "result": result,
        }

    @classmethod
    def sync_cache(cls) -> None:
        if cls._arcana_cache is not None:
            temp_path = CACHE_JSON.with_suffix(".json.tmp")
            temp_path.write_text(
                json.dumps(cls._arcana_cache, ensure_ascii=False),
                encoding="utf-8",
            )
            temp_path.replace(CACHE_JSON)


def is_april_fools_day() -> bool:
    today = datetime.now().date()
    return today.month == 4 and today.day == 1


def roll_arcana() -> dict:
    if is_april_fools_day():
        return {"number": "0", "isReversed": randint(0, 1)}
    return {"number": str(randint(0, 21)), "isReversed": randint(0, 1)}


async def is_arcana_msg(bot: Bot, event: GroupMessageEvent, state: T_State) -> bool:
    plain = event.get_plaintext().strip()
    if plain == "牛牛塔罗牌":
        return True
    return event_targets_self(event) and plain == "塔罗牌"


arcana_cmd = on_message(
    rule=Rule(is_arcana_msg),
    priority=3,
    block=True,
    permission=group_message_permission_for_command("arcana.draw"),
)

register_plugin_startup_ready("arcana", ["arcana.draw"])


@arcana_cmd.handle()
async def handle_arcana_msg(bot: Bot, event: GroupMessageEvent, state: T_State):
    started_at = perf_counter()
    logger.info(
        format_plugin_event(
            "draw",
            f"Bot [{event.self_id}] began a tarot draw for user [{event.user_id}] in group [{event.group_id}]",
        )
    )
    try:
        result = roll_arcana()
        today = datetime.now().date().isoformat()
        async with lock:
            cache = Arcana.get_arcana_cache()
            userid = str(event.user_id)
            cached = cache.get(userid)
            if (
                cached
                and cached.get("time") == today
                and isinstance(cached.get("result"), dict)
            ):
                result = cached["result"]
            else:
                Arcana.update_arcana_cache(userid, result)
                await asyncio.to_thread(Arcana.sync_cache)

        arcana = Arcana.get_arcana_cards()
        card = arcana[result["number"]]
        reversed_flag = bool(result["isReversed"])
        position = "逆位" if reversed_flag else "正位"
        card_name = f"{card['name']}（{position}）"
        info = card["info"]
        description = (
            info["reverseDescription"] if reversed_flag else info["description"]
        )
        image_path = PLUGIN_DIR / (
            info["reverseImgUrl"] if reversed_flag else info["imgUrl"]
        )
        image_bytes = await asyncio.to_thread(image_path.read_bytes)
        msg: Message = (
            MessageSegment.image(file=image_bytes)
            + MessageSegment.at(event.user_id)
            + MessageSegment.text(f" 看看博士抽到了什么：\n{card_name}\n{description}")
        )
        await bot.send(event, msg)
    except Exception as exc:
        logger.exception(
            format_plugin_event(
                "draw",
                f"Bot [{event.self_id}] failed to draw for user [{event.user_id}] "
                f"in group [{event.group_id}]: {type(exc).__name__}",
            )
        )
        raise

    elapsed_ms = round((perf_counter() - started_at) * 1000)
    logger.info(
        format_plugin_event(
            "draw",
            f"Bot [{event.self_id}] drew [{card_name}] for user [{event.user_id}] "
            f"in group [{event.group_id}] in [{elapsed_ms}ms]",
        )
    )
    await arcana_cmd.finish()


@driver.on_shutdown
async def on_shutdown():
    async with lock:
        await asyncio.to_thread(Arcana.sync_cache)
        logger.info("Arcana cache synced on shutdown.")
