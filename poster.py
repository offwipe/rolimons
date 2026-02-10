import os
import asyncio
import aiohttp
import hashlib
import json
import tempfile
from datetime import datetime, timezone
from typing import Optional, Tuple, List, Dict, Any, Set

BOT_TOKEN = ""
_TOKEN_FILE = "bot_token.txt"
_STORE_PATH = "poster_data.json"
_store: Dict[str, list] = {}
# Verification, configs, inventory, and ad sniper data save to poster_data.json (same folder as this script).
# Discord bot token can be set here as BOT_TOKEN, or in bot_token.txt, or entered when prompted at startup (saved to bot_token.txt).

def _data_dir():
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except Exception:
        return os.getcwd()

def _store_path_abs():
    if os.path.isabs(_STORE_PATH):
        return _STORE_PATH
    return os.path.join(_data_dir(), _STORE_PATH)

def _token_file_abs():
    if os.path.isabs(_TOKEN_FILE):
        return _TOKEN_FILE
    return os.path.join(_data_dir(), _TOKEN_FILE)
_db_lock = asyncio.Lock()

import discord
from discord.ext import commands
from discord import app_commands

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

verification_data = {}
_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.rolimons.com",
    "Referer": "https://www.rolimons.com/",
}


def _serialize_store(s: Dict[str, list]) -> str:
    return json.dumps(s, indent=2)


def _deserialize_store(raw: str) -> Dict[str, list]:
    return json.loads(raw)


async def _load_store():
    global _store
    path = _store_path_abs()
    try:
        if os.path.isfile(path):
            loop = asyncio.get_event_loop()
            with open(path, "r", encoding="utf-8") as f:
                data = await loop.run_in_executor(None, f.read)
            _store = _deserialize_store(data)
        else:
            _store = {}
    except Exception:
        _store = {}
    for key in ("user_accounts", "user_trade_configs", "user_inventory", "retry_queue", "ad_sniper_tracked_items"):
        if key not in _store:
            _store[key] = []
    if "ad_sniper_settings" not in _store:
        _store["ad_sniper_settings"] = {}


async def _save_store():
    data = _serialize_store(_store)
    path = _store_path_abs()
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, lambda: open(path, "w", encoding="utf-8").write(data))


async def db_init():
    await _load_store()


async def get_roblox_user_id(username: str) -> Tuple[Optional[int], Optional[str]]:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "https://users.roblox.com/v1/usernames/users",
                json={"usernames": [username], "excludeBannedUsers": True},
                headers={"Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status != 200:
                    return None, None
                data = await resp.json()
                if data.get("data") and len(data["data"]) > 0:
                    u = data["data"][0]
                    return u.get("id"), u.get("name")
                return None, None
    except Exception:
        return None, None


async def get_rolimons_phrase(user_id: int) -> Optional[str]:
    try:
        async with aiohttp.ClientSession(headers=_BROWSER_HEADERS) as session:
            await session.get("https://www.rolimons.com/")
            async with session.get(f"https://api.rolimons.com/auth/v1/getphrase/{user_id}") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("phrase")
                return None
    except Exception:
        return None


async def verify_phrase_and_get_cookies(user_id: int, phrase: str) -> Tuple[bool, Optional[str], Optional[str]]:
    from yarl import URL
    jar = aiohttp.CookieJar(unsafe=True)
    try:
        async with aiohttp.ClientSession(headers=_BROWSER_HEADERS, cookie_jar=jar) as session:
            await session.get("https://www.rolimons.com/")
            async with session.post(
                f"https://api.rolimons.com/auth/v1/verifyphrase/{user_id}",
                json={"phrase": phrase},
                headers={"Content-Type": "application/json"},
            ) as resp:
                if resp.status != 200:
                    return False, None, None
                data = await resp.json()
                if not data.get("success"):
                    return False, None, None
                cookies = jar.filter_cookies(URL("https://www.rolimons.com"))
                roli_verification = cookies.get("_RoliVerification")
                roli_data = cookies.get("_RoliData")
                rv = roli_verification.value if roli_verification else None
                rd = roli_data.value if roli_data else None
                return True, rv, rd
    except Exception:
        return False, None, None


_item_name_to_id = {}
_item_acronym_to_id = {}
_item_cache_loaded = False


async def _load_item_cache() -> None:
    global _item_name_to_id, _item_acronym_to_id, _item_cache_loaded
    if _item_cache_loaded:
        return
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                "https://api.rolimons.com/items/v2/itemdetails",
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    return
                data = await resp.json()
                items = data.get("items") or {}
                for item_id_str, item_data in items.items():
                    try:
                        item_id = int(item_id_str)
                        name = None
                        acronym = None
                        if isinstance(item_data, list) and len(item_data) >= 2:
                            name = (item_data[0] or "").strip().lower()
                            acronym = (item_data[1] or "").strip().lower()
                        elif isinstance(item_data, dict):
                            name = (item_data.get("name") or "").strip().lower()
                            acronym = (item_data.get("acronym") or "").strip().lower()
                        if name:
                            _item_name_to_id[name] = item_id
                        if acronym:
                            _item_acronym_to_id[acronym] = item_id
                    except (ValueError, TypeError, KeyError):
                        continue
                _item_cache_loaded = True
    except Exception:
        pass


async def lookup_item_id(token: str) -> Optional[int]:
    token = token.strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    await _load_item_cache()
    low = token.lower()
    if low in _item_acronym_to_id:
        return _item_acronym_to_id[low]
    if low in _item_name_to_id:
        return _item_name_to_id[low]
    for name, iid in _item_name_to_id.items():
        if low in name or name.startswith(low):
            return iid
    return None


VALID_REQUEST_TAGS = [
    "upgrade", "downgrade", "demand", "any", "rares", "rap", "wishlist", "robux", "adds", "projecteds",
]


def parse_request_tags(raw: str) -> Tuple[List[str], List[str]]:
    """Parse comma-separated Rolimons request tags. Returns (valid_lowercase_tags, invalid_entries)."""
    valid = []
    invalid = []
    for part in (p.strip() for p in raw.split(",") if p.strip()):
        low = part.lower()
        if low in VALID_REQUEST_TAGS:
            if low not in valid:
                valid.append(low)
        else:
            invalid.append(part)
    return valid, invalid


async def resolve_item_inputs(raw: str) -> Tuple[List[int], List[str]]:
    ids = []
    failed = []
    for part in (p.strip() for p in raw.split(",") if p.strip()):
        iid = await lookup_item_id(part)
        if iid is not None:
            ids.append(iid)
        else:
            failed.append(part)
    return ids, failed


async def fetch_player_assets(roblox_user_id: int) -> List[Tuple[int, str, bool]]:
    out = []
    try:
        async with aiohttp.ClientSession(headers=_BROWSER_HEADERS) as session:
            async with session.get(
                f"https://api.rolimons.com/players/v1/playerassets/{roblox_user_id}",
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    return out
                data = await resp.json()
                assets = data.get("playerAssets") or {}
                for item_id_str, arr in assets.items():
                    try:
                        item_id = int(item_id_str)
                        on_hold = False
                        if isinstance(arr, list) and len(arr) > 2:
                            on_hold = arr[2] == 1
                        out.append((item_id, f"Item_{item_id}", on_hold))
                    except (ValueError, TypeError):
                        continue
                return out
    except Exception:
        return out


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def add_account(discord_user_id: int, roblox_user_id: int, roblox_username: str, roli_verification: str, roli_data: str) -> Tuple[bool, Any]:
    try:
        async with _db_lock:
            for u in _store["user_accounts"]:
                if u["discord_user_id"] == discord_user_id and u["roblox_user_id"] == roblox_user_id:
                    return False, "Account already linked"
            for u in _store["user_accounts"]:
                if u["discord_user_id"] == discord_user_id:
                    u["is_active"] = False
            _store["user_accounts"].append({
                "discord_user_id": discord_user_id,
                "roblox_user_id": roblox_user_id,
                "roblox_username": roblox_username,
                "roli_verification": roli_verification,
                "roli_data": roli_data,
                "is_active": True,
                "auto_posting": False,
                "posting_delay_minutes": 20,
                "last_trade_post": None,
                "total_ads_posted": 0,
                "current_config_cycle": 0,
                "robux_offer": 0,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            })
            await _save_store()
        return True, None
    except Exception as e:
        return False, str(e)


async def get_user_verification(discord_user_id: int) -> Optional[dict]:
    try:
        async with _db_lock:
            for u in _store["user_accounts"]:
                if u["discord_user_id"] == discord_user_id and u.get("is_active", True):
                    return dict(u)
        return None
    except Exception:
        return None


async def get_all_active_users() -> List[dict]:
    try:
        async with _db_lock:
            users = [u for u in _store["user_accounts"] if u.get("auto_posting") and u.get("is_active", True)]
            users.sort(key=lambda r: (r.get("last_trade_post") is None, r.get("last_trade_post") or ""))
        return [dict(u) for u in users]
    except Exception:
        return []


async def save_inventory(discord_user_id: int, roblox_user_id: int, items: List[Tuple[int, str, bool]]) -> bool:
    try:
        async with _db_lock:
            _store["user_inventory"] = [x for x in _store["user_inventory"] if x["discord_user_id"] != discord_user_id or x["roblox_user_id"] != roblox_user_id]
            for i in items:
                _store["user_inventory"].append({
                    "discord_user_id": discord_user_id,
                    "roblox_user_id": roblox_user_id,
                    "item_id": i[0],
                    "item_name": i[1],
                    "is_on_hold": i[2],
                    "created_at": _now_iso(),
                })
            await _save_store()
        return True
    except Exception:
        return False


async def get_user_inventory(discord_user_id: int, roblox_user_id: int) -> List[dict]:
    try:
        async with _db_lock:
            rows = [x for x in _store["user_inventory"] if x["discord_user_id"] == discord_user_id and x["roblox_user_id"] == roblox_user_id]
        return [{"item_id": r["item_id"], "item_name": r["item_name"], "is_on_hold": r.get("is_on_hold", False)} for r in rows]
    except Exception:
        return []


async def get_next_config_id(discord_user_id: int, roblox_user_id: int) -> Optional[int]:
    try:
        async with _db_lock:
            used = {c["config_id"] for c in _store["user_trade_configs"] if c["discord_user_id"] == discord_user_id and c["roblox_user_id"] == roblox_user_id}
        for i in range(1, 26):
            if i not in used:
                return i
        return None
    except Exception:
        return None


async def save_config(discord_user_id: int, roblox_user_id: int, offer: List[int], request: List[int], tags: List[str], robux: Optional[int] = None) -> Tuple[bool, str]:
    try:
        cid = await get_next_config_id(discord_user_id, roblox_user_id)
        if not cid:
            return False, "Max configs reached (25)"
        now = _now_iso()
        async with _db_lock:
            _store["user_trade_configs"].append({
                "discord_user_id": discord_user_id,
                "roblox_user_id": roblox_user_id,
                "config_id": cid,
                "offer_items": offer,
                "request_items": request,
                "request_tags": tags or [],
                "robux_offer": robux,
                "failure_count": 0,
                "created_at": now,
                "updated_at": now,
            })
            await _save_store()
        return True, f"Config #{cid} saved"
    except Exception as e:
        return False, str(e)


async def get_user_configs(discord_user_id: int, roblox_user_id: int) -> List[Dict[str, Any]]:
    async with _db_lock:
        configs = [c for c in _store["user_trade_configs"] if c["discord_user_id"] == discord_user_id and c["roblox_user_id"] == roblox_user_id]
    configs.sort(key=lambda x: x["config_id"])
    return configs


async def delete_config(discord_user_id: int, roblox_user_id: int, config_id: int) -> bool:
    async with _db_lock:
        before = len(_store["user_trade_configs"])
        _store["user_trade_configs"] = [
            c for c in _store["user_trade_configs"]
            if not (c["discord_user_id"] == discord_user_id and c["roblox_user_id"] == roblox_user_id and c["config_id"] == config_id)
        ]
        if len(_store["user_trade_configs"]) < before:
            await _save_store()
            return True
    return False


async def create_ad(user_data: dict, offer_item_ids: List[int], request_item_ids: List[int], request_tags: List[str], offer_robux: int = 0) -> Tuple[bool, Optional[str]]:
    headers = {
        "Content-Type": "application/json",
        "Origin": "https://www.rolimons.com",
        "Referer": "https://www.rolimons.com/",
        "User-Agent": _BROWSER_HEADERS["User-Agent"],
        "Cookie": f"_RoliVerification={user_data['roli_verification']}; _RoliData={user_data['roli_data']}",
    }
    payload = {
        "player_id": user_data["roblox_user_id"],
        "offer_item_ids": offer_item_ids,
        "request_item_ids": request_item_ids,
        "request_tags": request_tags,
    }
    if offer_robux and offer_robux > 0:
        payload["offer_robux"] = int(offer_robux)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "https://api.rolimons.com/tradeads/v1/createad",
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status in (200, 201):
                    return True, None
                text = await resp.text()
                return False, text[:300]
    except Exception as e:
        return False, str(e)[:300]


async def increment_ad_count(discord_user_id: int, roblox_user_id: int) -> None:
    try:
        async with _db_lock:
            for u in _store["user_accounts"]:
                if u["discord_user_id"] == discord_user_id and u["roblox_user_id"] == roblox_user_id:
                    u["total_ads_posted"] = u.get("total_ads_posted", 0) + 1
                    u["last_trade_post"] = _now_iso()
                    u["updated_at"] = _now_iso()
                    break
            await _save_store()
    except Exception:
        pass


async def post_trade_ad(discord_user_id: int, roblox_user_id: int, user_data: dict) -> bool:
    try:
        async with _db_lock:
            configs = [c for c in _store["user_trade_configs"] if c["discord_user_id"] == discord_user_id and c["roblox_user_id"] == roblox_user_id]
            configs.sort(key=lambda x: x["config_id"])
        if not configs:
            return False
        cycle = user_data.get("current_config_cycle", 0)
        next_cfg = None
        for c in configs:
            if c["config_id"] > cycle:
                next_cfg = c
                break
        if next_cfg is None:
            next_cfg = configs[0]
        async with _db_lock:
            for u in _store["user_accounts"]:
                if u["discord_user_id"] == discord_user_id and u["roblox_user_id"] == roblox_user_id:
                    u["current_config_cycle"] = next_cfg["config_id"]
                    u["updated_at"] = _now_iso()
                    break
            await _save_store()

        inv = await get_user_inventory(discord_user_id, roblox_user_id)
        inv_ids = [x["item_id"] for x in inv]
        offer_ids = [x for x in next_cfg["offer_items"] if x in inv_ids]
        if not offer_ids:
            return False
        robux = next_cfg.get("robux_offer") or user_data.get("robux_offer") or 0
        success, err = await create_ad(
            user_data,
            offer_ids,
            list(next_cfg["request_items"]),
            list(next_cfg["request_tags"] or []),
            int(robux) if robux else 0,
        )
        if success:
            await increment_ad_count(discord_user_id, roblox_user_id)
            return True
        return False
    except Exception:
        return False


retry_queue = []


async def auto_posting_loop():
    while True:
        try:
            users = await get_all_active_users()
            for user_data in users:
                try:
                    last = user_data.get("last_trade_post")
                    delay_min = user_data.get("posting_delay_minutes") or 20
                    min_seconds = max(900, delay_min * 60)
                    if last:
                        then = last.replace(tzinfo=None) if last.tzinfo else last
                        delta = (datetime.now(timezone.utc) - then).total_seconds()
                        if delta < min_seconds:
                            continue
                    inv = await fetch_player_assets(user_data["roblox_user_id"])
                    await save_inventory(user_data["discord_user_id"], user_data["roblox_user_id"], inv)
                    ok = await post_trade_ad(
                        user_data["discord_user_id"],
                        user_data["roblox_user_id"],
                        user_data,
                    )
                    if ok:
                        pass
                except Exception:
                    pass
                await asyncio.sleep(2)
            await asyncio.sleep(30)
        except Exception:
            await asyncio.sleep(30)


class VerifyView(discord.ui.View):
    def __init__(self, roblox_user_id: int, roblox_username: str, timeout: float = 300.0):
        super().__init__(timeout=timeout)
        self.roblox_user_id = roblox_user_id
        self.roblox_username = roblox_username

    @discord.ui.button(label="Receive Code", style=discord.ButtonStyle.primary, row=0)
    async def receive_code(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        phrase = await get_rolimons_phrase(self.roblox_user_id)
        if not phrase:
            await interaction.followup.send("Could not get code. Try again later.", ephemeral=True)
            return
        verification_data[interaction.user.id] = {
            "phrase": phrase,
            "roblox_user_id": str(self.roblox_user_id),
            "roblox_username": self.roblox_username,
        }
        embed = discord.Embed(title="Verification Code", color=0x5865F2)
        embed.add_field(name="Code", value=f"```\n{phrase}\n```", inline=False)
        embed.add_field(
            name="Steps",
            value="1. Open Roblox profile and edit About.\n2. Paste the code and save.\n3. Click Verify Account below.",
            inline=False,
        )
        view = VerifyCompleteView(self.roblox_user_id, self.roblox_username)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)


class VerifyCompleteView(discord.ui.View):
    def __init__(self, roblox_user_id: int, roblox_username: str, timeout: float = 600.0):
        super().__init__(timeout=timeout)
        self.roblox_user_id = roblox_user_id
        self.roblox_username = roblox_username

    @discord.ui.button(label="Verify Account", style=discord.ButtonStyle.success, row=0)
    async def verify_account(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        data = verification_data.get(interaction.user.id, {})
        phrase = data.get("phrase")
        if not phrase:
            await interaction.followup.send("Run Receive Code again first.", ephemeral=True)
            return
        await interaction.followup.send("Verifying...", ephemeral=True)
        ok, roli_v, roli_d = await verify_phrase_and_get_cookies(self.roblox_user_id, phrase)
        if not ok:
            await interaction.followup.send("Verification failed. Check the code is in your Roblox About and try again.", ephemeral=True)
            return
        if not roli_v or not roli_d:
            await interaction.followup.send("Verification succeeded but session could not be saved. Try again or use the browser method.", ephemeral=True)
            return
        success, msg = await add_account(
            interaction.user.id,
            self.roblox_user_id,
            self.roblox_username,
            roli_v,
            roli_d,
        )
        if interaction.user.id in verification_data:
            del verification_data[interaction.user.id]
        if not success:
            await interaction.followup.send(f"Failed to add account: {msg}", ephemeral=True)
            return
        inv = await fetch_player_assets(self.roblox_user_id)
        await save_inventory(interaction.user.id, self.roblox_user_id, inv)
        embed = discord.Embed(
            title="Account Added",
            description=f"**{self.roblox_username}** is now linked. Add trade configs and enable posting from the dashboard.",
            color=0x00FF00,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)


class MainMenuView(discord.ui.View):
    def __init__(self, user_id: int, bot_ref=None):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.bot_ref = bot_ref

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    @discord.ui.button(label="Add Config", style=discord.ButtonStyle.primary, row=0)
    async def add_config_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AddConfigModal(self.user_id))

    @discord.ui.button(label="Refresh Inventory", style=discord.ButtonStyle.secondary, row=0)
    async def refresh_inv_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        user = await get_user_verification(self.user_id)
        if not user:
            await interaction.followup.send("Verify an account first.", ephemeral=True)
            return
        inv = await fetch_player_assets(user["roblox_user_id"])
        await save_inventory(self.user_id, user["roblox_user_id"], inv)
        await interaction.followup.send(f"Inventory refreshed: {len(inv)} items.", ephemeral=True)

    @discord.ui.button(label="Start Posting", style=discord.ButtonStyle.success, row=1)
    async def start_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await set_auto_posting(self.user_id, True)
        await interaction.followup.send("Auto-posting enabled. Ads will post based on your delay.", ephemeral=True)

    @discord.ui.button(label="Stop Posting", style=discord.ButtonStyle.danger, row=1)
    async def stop_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        await set_auto_posting(self.user_id, False)
        await interaction.followup.send("Auto-posting disabled.", ephemeral=True)

    @discord.ui.button(label="Manage configs", style=discord.ButtonStyle.secondary, row=2)
    async def manage_configs_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        user = await get_user_verification(self.user_id)
        if not user:
            await interaction.followup.send("Verify an account first.", ephemeral=True)
            return
        configs = await get_user_configs(self.user_id, user["roblox_user_id"])
        if not configs:
            await interaction.followup.send("No configs saved. Use **Add Config** to create one.", ephemeral=True)
            return
        lines = []
        for c in configs:
            tags_str = ", ".join(c.get("request_tags") or []) or "none"
            robux_str = str(c.get("robux_offer") or 0)
            lines.append(f"**#{c['config_id']}** — offer {len(c.get('offer_items') or [])} items, request {len(c.get('request_items') or [])} items, tags: {tags_str}, robux: {robux_str}")
        embed = discord.Embed(title="Your configs", description="\n".join(lines), color=0x5865F2)
        embed.set_footer(text="Use the dropdown below to delete a config.")
        view = ConfigDeleteView(self.user_id, user["roblox_user_id"], configs)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)


class ConfigDeleteView(discord.ui.View):
    def __init__(self, user_id: int, roblox_user_id: int, configs: List[Dict[str, Any]]):
        super().__init__(timeout=120)
        self.user_id = user_id
        self.roblox_user_id = roblox_user_id
        self.configs = configs
        opts = [discord.SelectOption(label=f"Delete config #{c['config_id']}", value=str(c["config_id"])) for c in configs]
        self.select = discord.ui.Select(placeholder="Delete a config...", options=opts, row=0)
        self.select.callback = self._on_select
        self.add_item(self.select)

    async def _on_select(self, interaction: discord.Interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Not your menu.", ephemeral=True)
            return
        config_id = int(self.select.values[0])
        deleted = await delete_config(self.user_id, self.roblox_user_id, config_id)
        if deleted:
            await interaction.response.send_message(f"Config #{config_id} deleted.", ephemeral=True)
        else:
            await interaction.response.send_message(f"Could not delete config #{config_id}.", ephemeral=True)


class AddConfigModal(discord.ui.Modal, title="Add Trade Config"):
    offer_input = discord.ui.TextInput(
        label="Offer items (names, acronyms, or IDs)",
        placeholder="CF, SSHF, 12345 or mix",
        required=True,
        max_length=500,
    )
    request_input = discord.ui.TextInput(
        label="Request items (names, acronyms, or IDs)",
        placeholder="Yum, 67890 or mix",
        required=True,
        max_length=500,
    )
    tags_input = discord.ui.TextInput(
        label="Request tags (optional)",
        placeholder="rares, demand, adds, upgrade, downgrade, any, rap, wishlist, robux, projecteds",
        required=False,
        max_length=200,
    )
    robux_input = discord.ui.TextInput(label="Offer Robux (optional)", placeholder="0", required=False, max_length=10)

    def __init__(self, user_id: int):
        super().__init__()
        self.user_id = user_id

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        user = await get_user_verification(self.user_id)
        if not user:
            await interaction.followup.send("Verify an account first.", ephemeral=True)
            return
        offer_ids, offer_failed = await resolve_item_inputs(self.offer_input.value)
        request_ids, request_failed = await resolve_item_inputs(self.request_input.value)
        if offer_failed or request_failed:
            parts = []
            if offer_failed:
                parts.append(f"Offer not found: {', '.join(offer_failed)}")
            if request_failed:
                parts.append(f"Request not found: {', '.join(request_failed)}")
            await interaction.followup.send(" ".join(parts), ephemeral=True)
            return
        if not offer_ids:
            await interaction.followup.send("Enter at least one offer item (name, acronym, or ID).", ephemeral=True)
            return
        if not request_ids:
            await interaction.followup.send("Enter at least one request item (name, acronym, or ID).", ephemeral=True)
            return
        tags, invalid_tags = parse_request_tags(self.tags_input.value)
        robux = None
        if self.robux_input.value.strip():
            try:
                robux = int(self.robux_input.value.strip())
            except ValueError:
                pass
        ok, msg = await save_config(
            self.user_id,
            user["roblox_user_id"],
            offer_ids,
            request_ids,
            tags,
            robux,
        )
        if not ok:
            await interaction.followup.send(f"Error: {msg}", ephemeral=True)
        else:
            out = msg
            if invalid_tags:
                out += f" (Invalid tags ignored: {', '.join(invalid_tags)}. Valid: {', '.join(VALID_REQUEST_TAGS)})"
            await interaction.followup.send(out, ephemeral=True)


@bot.event
async def on_ready():
    await db_init()
    try:
        synced = await bot.tree.sync()
        print(f"Synced {len(synced)} command(s)")
    except Exception as e:
        print(f"Sync error: {e}")
    asyncio.create_task(auto_posting_loop())
    asyncio.create_task(ad_sniper_polling_loop())
    print(f"{bot.user} is ready")


@bot.tree.command(name="verify", description="Verify your Roblox account")
@app_commands.describe(username="Your Roblox username")
async def verify_cmd(interaction: discord.Interaction, username: str):
    await interaction.response.defer(ephemeral=True)
    username = username.strip()
    roblox_id, resolved_name = await get_roblox_user_id(username)
    if not roblox_id:
        await interaction.followup.send(f"User not found: {username}", ephemeral=True)
        return
    name = resolved_name or username
    embed = discord.Embed(title="Verification", color=0x5865F2)
    embed.add_field(name="Username", value=name, inline=True)
    embed.add_field(name="Roblox ID", value=str(roblox_id), inline=True)
    view = VerifyView(roblox_id, name)
    await interaction.followup.send(embed=embed, view=view, ephemeral=True)


@bot.tree.command(name="dashboard", description="Open your dashboard")
async def dashboard_cmd(interaction: discord.Interaction):
    await interaction.response.defer()
    user = await get_user_verification(interaction.user.id)
    if not user:
        embed = discord.Embed(
            title="No Account",
            description="Use /verify <username> to link your Roblox account first.",
            color=0xFF6B6B,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)
        return
    embed = discord.Embed(
        title="Dashboard",
        description=f"Account: **{user['roblox_username']}**\nPosts: {user.get('total_ads_posted', 0)}\nAuto-posting: {'On' if user.get('auto_posting') else 'Off'}",
        color=0x5865F2,
    )
    view = MainMenuView(interaction.user.id, interaction.client)
    await interaction.followup.send(embed=embed, view=view)


def _get_token():
    token = BOT_TOKEN.strip()
    if token:
        return token
    path = _token_file_abs()
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                token = f.read().strip()
            if token:
                return token
    except Exception:
        pass
    return None


def _save_token(token: str) -> bool:
    try:
        path = _token_file_abs()
        with open(path, "w", encoding="utf-8") as f:
            f.write(token.strip())
        return True
    except Exception:
        return False


async def update_posting_delay(discord_user_id: int, minutes: int) -> None:
    try:
        async with _db_lock:
            for u in _store["user_accounts"]:
                if u["discord_user_id"] == discord_user_id and u.get("is_active", True):
                    u["posting_delay_minutes"] = minutes
            await _save_store()
    except Exception:
        pass


async def set_auto_posting(discord_user_id: int, enabled: bool) -> None:
    try:
        async with _db_lock:
            for u in _store["user_accounts"]:
                if u["discord_user_id"] == discord_user_id:
                    u["auto_posting"] = enabled
            await _save_store()
    except Exception:
        pass


_sniper_posted_ids: Set[str] = set()
_sniper_user_item_cache: Dict[str, float] = {}
_sniper_content_hash_cache: Dict[str, float] = {}
_sniper_exact_duplicate: Set[str] = set()
_item_details_cache: Dict[str, Any] = {}
_item_details_cache_time: float = 0.0


def _sniper_get_item_info(item_id: int, item_details: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        item_data = item_details.get(str(item_id))
        if not item_data:
            return None
        if isinstance(item_data, list) and len(item_data) >= 6:
            name = item_data[0] if item_data[0] else f"Item {item_id}"
            value = item_data[4] if len(item_data) > 4 else (item_data[2] if len(item_data) > 2 else 0)
            rap = item_data[3] if len(item_data) > 3 else 0
            return {"id": item_id, "name": name, "value": value or 0, "rap": rap or 0, "imageUrl": f"https://thumbnails.roblox.com/v1/assets?assetIds={item_id}&size=420x420&format=Png&isCircular=false"}
        return None
    except Exception:
        return None


async def _sniper_fetch_item_details() -> Dict[str, Any]:
    global _item_details_cache, _item_details_cache_time
    import time
    t = time.time()
    if _item_details_cache and (t - _item_details_cache_time) < 300:
        return _item_details_cache
    try:
        async with aiohttp.ClientSession(headers=_BROWSER_HEADERS) as session:
            async with session.get("https://api.rolimons.com/items/v2/itemdetails", timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data.get("success") and "items" in data:
                        _item_details_cache = data["items"]
                        _item_details_cache_time = t
                        return _item_details_cache
    except Exception:
        pass
    return _item_details_cache if _item_details_cache else {}


async def _sniper_get_recent_ads() -> Optional[List]:
    try:
        async with aiohttp.ClientSession(headers=_BROWSER_HEADERS) as session:
            async with session.get("https://api.rolimons.com/tradeads/v1/getrecentads", timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data.get("success") and "trade_ads" in data:
                        return data["trade_ads"]
    except Exception:
        pass
    return None


def _sniper_parse_ad(ad_array: list, item_details: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        if not isinstance(ad_array, list) or len(ad_array) < 6:
            return None
        ad_id = str(ad_array[0])
        timestamp = ad_array[1]
        roblox_user_id = str(ad_array[2])
        username = ad_array[3]
        offer_data = ad_array[4] if isinstance(ad_array[4], dict) else {}
        request_data = ad_array[5] if isinstance(ad_array[5], dict) else {}
        request_items = request_data.get("items", [])
        if not request_items:
            return None
        request_parsed = []
        request_value = request_rap = 0
        for iid in request_items:
            info = _sniper_get_item_info(int(iid), item_details)
            if info:
                request_parsed.append(info)
                request_value += info.get("value", 0)
                request_rap += info.get("rap", 0)
        offer_items = offer_data.get("items", [])
        offer_parsed = []
        offer_value = offer_rap = 0
        for iid in offer_items:
            info = _sniper_get_item_info(int(iid), item_details)
            if info:
                offer_parsed.append(info)
                offer_value += info.get("value", 0)
                offer_rap += info.get("rap", 0)
        robux = offer_data.get("robux", 0)
        offer_value += robux
        request_tags = request_data.get("tags", [])
        value_diff = offer_value - request_value
        rap_diff = offer_rap - request_rap
        ad_time = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        if (datetime.now(timezone.utc) - ad_time).total_seconds() > 90:
            return None
        time_str = f"{int((datetime.now(timezone.utc) - ad_time).total_seconds())} seconds ago"
        profile_url = f"https://www.rolimons.com/player/{roblox_user_id}"
        send_trade_url = f"https://www.roblox.com/users/{roblox_user_id}/trade"
        return {
            "adId": hashlib.md5(f"{ad_id}-{username}-{roblox_user_id}-{','.join(map(str, offer_items))}-{','.join(map(str, request_items))}".encode()).hexdigest(),
            "adIdOriginal": ad_id,
            "timestamp": timestamp,
            "robloxUserId": roblox_user_id,
            "username": username,
            "profileUrl": profile_url,
            "sendTradeUrl": send_trade_url,
            "offerItems": offer_parsed,
            "requestItems": request_parsed,
            "requestTags": request_tags,
            "offerValue": offer_value,
            "requestValue": request_value,
            "valueDiff": value_diff,
            "rapDiff": rap_diff,
            "time": time_str,
            "adTime": ad_time,
        }
    except Exception:
        return None


def _sniper_check_duplicate(ad: Dict[str, Any], tracked_item_id: str) -> bool:
    t_ms = datetime.now(timezone.utc).timestamp() * 1000
    if ad["adId"] in _sniper_posted_ids:
        return True
    key = f"{ad['username']}-{tracked_item_id}"
    if key in _sniper_user_item_cache and (t_ms - _sniper_user_item_cache[key]) < 15 * 60 * 1000:
        return True
    key2 = f"{ad['username']}-{tracked_item_id}-{ad['adId']}"
    if key2 in _sniper_content_hash_cache and (t_ms - _sniper_content_hash_cache[key2]) < 15 * 60 * 1000:
        return True
    key3 = f"{ad['username']}-{ad.get('time', '')}-{tracked_item_id}"
    if key3 in _sniper_exact_duplicate:
        return True
    return False


def _sniper_mark_posted(ad: Dict[str, Any], tracked_item_id: str) -> None:
    t_ms = datetime.now(timezone.utc).timestamp() * 1000
    _sniper_posted_ids.add(ad["adId"])
    _sniper_user_item_cache[f"{ad['username']}-{tracked_item_id}"] = t_ms
    _sniper_content_hash_cache[f"{ad['username']}-{tracked_item_id}-{ad['adId']}"] = t_ms
    _sniper_exact_duplicate.add(f"{ad['username']}-{ad.get('time', '')}-{tracked_item_id}")


def _sniper_create_embed(ad: Dict[str, Any], tracked_item_id: str, item_name: str) -> Dict[str, Any]:
    color = 0x2ecc40 if ad.get("valueDiff", 0) >= 0 else 0xe74c3c
    embed = {
        "title": f"Trade Request: {item_name}",
        "description": f"User: **{ad['username']}** | Posted: {ad.get('time', '')}\nValue Difference: **{ad.get('valueDiff', 0):,}** | Offer **{ad.get('offerValue', 0):,}** | Request **{ad.get('requestValue', 0):,}**",
        "color": color,
        "url": ad.get("sendTradeUrl", ""),
        "fields": [],
        "footer": {"text": "Ad Sniper"},
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    if ad.get("offerItems"):
        offer_text = [f"{i}. {x['name']} ({x.get('value', 0):,})" for i, x in enumerate(ad["offerItems"][:10], 1)]
        if len(ad["offerItems"]) > 10:
            offer_text.append(f"... and {len(ad['offerItems']) - 10} more")
        embed["fields"].append({"name": "Offering", "value": "\n".join(offer_text), "inline": False})
    if ad.get("requestItems"):
        request_text = []
        for i, x in enumerate(ad["requestItems"][:10], 1):
            if str(x.get("id")) == str(tracked_item_id):
                request_text.append(f"{i}. **{x['name']}** ({x.get('value', 0):,}) ⭐")
            else:
                request_text.append(f"{i}. {x['name']} ({x.get('value', 0):,})")
        if len(ad["requestItems"]) > 10:
            request_text.append(f"... and {len(ad['requestItems']) - 10} more")
        embed["fields"].append({"name": "Requesting", "value": "\n".join(request_text), "inline": False})
    embed["fields"].append({"name": "Quick Links", "value": f"[Profile]({ad.get('profileUrl', '')}) | [Send Trade]({ad.get('sendTradeUrl', '')})", "inline": False})
    return embed


def _sniper_process_ads(parsed_ads: List[Dict], tracked_items: List[Dict]) -> List[Dict[str, Any]]:
    results = []
    tracked_ids = {str(t["item_id"]) for t in tracked_items}
    for ad in parsed_ads:
        request_ids = {str(x.get("id")) for x in ad.get("requestItems", [])}
        matched = tracked_ids & request_ids
        if not matched:
            continue
        for mid in matched:
            if _sniper_check_duplicate(ad, mid):
                continue
            trackings = [t for t in tracked_items if str(t["item_id"]) == mid]
            for tr in trackings:
                started = tr.get("tracking_started_at")
                if started:
                    try:
                        if isinstance(started, str):
                            started = datetime.fromisoformat(started.replace("Z", "+00:00"))
                        if started.tzinfo is None:
                            started = started.replace(tzinfo=timezone.utc)
                        if ad["adTime"] < started:
                            continue
                    except Exception:
                        pass
                item_name = next((x["name"] for x in ad.get("requestItems", []) if str(x.get("id")) == mid), f"Item {mid}")
                results.append({"ad": ad, "tracking": tr, "matched_item_id": mid, "item_name": item_name})
    return results


_sniper_screenshot_pillow_warned = False


def _sniper_screenshot_path(ad: Dict[str, Any], tracked_item: Dict[str, Any]) -> Optional[str]:
    global _sniper_screenshot_pillow_warned
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        if not _sniper_screenshot_pillow_warned:
            _sniper_screenshot_pillow_warned = True
            print("[SNIPER] Screenshots require Pillow. Install with: pip install Pillow")
        return None
    font = None
    for path in ("arial.ttf", "Arial.ttf", "C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            if os.path.isfile(path):
                font = ImageFont.truetype(path, 14)
                break
        except Exception:
            continue
    if font is None:
        font = ImageFont.load_default()
    try:
        w, pad = 800, 12
        offer = ad.get("offerItems", [])[:10]
        request = ad.get("requestItems", [])[:10]
        rows_off = max(1, (len(offer) + 4) // 5)
        rows_req = max(1, (len(request) + 4) // 5)
        box = 70
        h = 60 + rows_off * (box + pad) + 30 + rows_req * (box + pad) + pad
        img = Image.new("RGB", (w, h), color="#23272A")
        draw = ImageDraw.Draw(img)
        y = pad
        draw.text((pad, y), f"{ad.get('username', '?')}  |  {ad.get('time', '')}", fill="#fff", font=font)
        y += 28
        draw.text((pad, y), "Offering:", fill="#99AAB5", font=font)
        y += 22
        for i, it in enumerate(offer):
            cx = pad + (i % 5) * (box + pad)
            cy = y + (i // 5) * (box + pad)
            draw.rectangle([cx, cy, cx + box, cy + box], outline="#40444B", width=2)
            name = (it.get("name") or "?")[:8]
            draw.text((cx + 2, cy + box - 18), name, fill="#fff", font=font)
        y += rows_off * (box + pad) + 10
        draw.text((pad, y), "Requesting:", fill="#99AAB5", font=font)
        y += 22
        for i, it in enumerate(request):
            cx = pad + (i % 5) * (box + pad)
            cy = y + (i // 5) * (box + pad)
            draw.rectangle([cx, cy, cx + box, cy + box], outline="#40444B", width=2)
            name = (it.get("name") or "?")[:8]
            draw.text((cx + 2, cy + box - 18), name, fill="#fff", font=font)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        img.save(path)
        return path
    except Exception as e:
        print(f"[SNIPER] Screenshot failed: {e}")
        return None


async def _sniper_send_webhook(webhook_url: str, embed_data: Dict[str, Any], screenshot_path: Optional[str] = None) -> bool:
    try:
        async with aiohttp.ClientSession() as session:
            if screenshot_path and os.path.isfile(screenshot_path):
                form = aiohttp.FormData()
                payload = {"embeds": [embed_data], "username": "Ad Sniper", "attachments": [{"id": 0, "filename": "ad.png"}]}
                form.add_field("payload_json", json.dumps(payload), content_type="application/json")
                with open(screenshot_path, "rb") as f:
                    form.add_field("files[0]", f.read(), filename="ad.png", content_type="image/png")
                async with session.post(webhook_url, data=form, timeout=aiohttp.ClientTimeout(total=30)) as r:
                    ok = r.status in (200, 204)
                    if ok:
                        try:
                            os.remove(screenshot_path)
                        except Exception:
                            pass
                    return ok
            async with session.post(webhook_url, json={"embeds": [embed_data], "username": "Ad Sniper"}, timeout=aiohttp.ClientTimeout(total=10)) as r:
                return r.status in (200, 204)
    except Exception as e:
        if screenshot_path and os.path.isfile(screenshot_path):
            try:
                os.remove(screenshot_path)
            except Exception:
                pass
        return False


async def _sniper_send_notifications(results: List[Dict[str, Any]]) -> None:
    for r in results:
        ad, tracking, mid, item_name = r["ad"], r["tracking"], r["matched_item_id"], r["item_name"]
        settings = r.get("settings", {})
        if not settings.get("enabled", False):
            continue
        webhook_url = (tracking.get("webhook_url") or "").strip()
        if not webhook_url:
            continue
        embed_data = _sniper_create_embed(ad, mid, item_name)
        screenshot_path = None
        if settings.get("screenshots", False):
            screenshot_path = _sniper_screenshot_path(ad, {"item_id": mid, "item_name": item_name})
            if screenshot_path:
                embed_data["image"] = {"url": "attachment://ad.png"}
        await _sniper_send_webhook(webhook_url, embed_data, screenshot_path)
        _sniper_mark_posted(ad, mid)


async def ad_sniper_polling_loop() -> None:
    await asyncio.sleep(10)
    while True:
        try:
            async with _db_lock:
                settings = _store.get("ad_sniper_settings", {})
                trackings = [t for t in _store.get("ad_sniper_tracked_items", []) if settings.get(str(t["user_id"]), {}).get("enabled", False)]
            if not trackings:
                await asyncio.sleep(30)
                continue
            item_details = await _sniper_fetch_item_details()
            if not item_details:
                await asyncio.sleep(30)
                continue
            raw_ads = await _sniper_get_recent_ads()
            if not raw_ads:
                await asyncio.sleep(30)
                continue
            parsed = []
            for arr in raw_ads:
                p = _sniper_parse_ad(arr, item_details)
                if p:
                    parsed.append(p)
            if not parsed:
                await asyncio.sleep(30)
                continue
            results = _sniper_process_ads(parsed, trackings)
            if results:
                async with _db_lock:
                    for r in results:
                        r["settings"] = dict(_store.get("ad_sniper_settings", {}).get(str(r["tracking"]["user_id"]), {}))
                await _sniper_send_notifications(results)
            await asyncio.sleep(30)
        except Exception as e:
            await asyncio.sleep(30)


async def sniper_track_item(user_id: int, item_id: str, webhook_url: Optional[str] = None) -> Tuple[bool, str]:
    async with _db_lock:
        existing = [t for t in _store["ad_sniper_tracked_items"] if t["user_id"] == user_id and str(t["item_id"]) == str(item_id)]
        if existing:
            existing[0]["webhook_url"] = (webhook_url or "").strip() or existing[0].get("webhook_url", "")
            existing[0]["tracking_started_at"] = _now_iso()
            await _save_store()
            return True, "Already tracking; updated."
        _store["ad_sniper_tracked_items"].append({
            "user_id": user_id,
            "item_id": str(item_id),
            "webhook_url": (webhook_url or "").strip(),
            "tracking_started_at": _now_iso(),
        })
        if str(user_id) not in _store["ad_sniper_settings"]:
            _store["ad_sniper_settings"][str(user_id)] = {"enabled": False, "screenshots": False}
        await _save_store()
    return True, f"Tracking item {item_id}"


async def sniper_untrack_item(user_id: int, item_id: str) -> bool:
    async with _db_lock:
        before = len(_store["ad_sniper_tracked_items"])
        _store["ad_sniper_tracked_items"] = [t for t in _store["ad_sniper_tracked_items"] if not (t["user_id"] == user_id and str(t["item_id"]) == str(item_id))]
        if len(_store["ad_sniper_tracked_items"]) < before:
            await _save_store()
            return True
    return False


async def sniper_get_tracked(user_id: int) -> List[Dict[str, Any]]:
    async with _db_lock:
        return [dict(t) for t in _store["ad_sniper_tracked_items"] if t["user_id"] == user_id]


async def sniper_set_enabled(user_id: int, enabled: bool) -> None:
    async with _db_lock:
        if str(user_id) not in _store["ad_sniper_settings"]:
            _store["ad_sniper_settings"][str(user_id)] = {"enabled": False, "screenshots": False}
        _store["ad_sniper_settings"][str(user_id)]["enabled"] = enabled
        await _save_store()


async def sniper_set_screenshots(user_id: int, enabled: bool) -> None:
    async with _db_lock:
        if str(user_id) not in _store["ad_sniper_settings"]:
            _store["ad_sniper_settings"][str(user_id)] = {"enabled": False, "screenshots": False}
        _store["ad_sniper_settings"][str(user_id)]["screenshots"] = enabled
        await _save_store()


async def sniper_get_settings(user_id: int) -> Dict[str, Any]:
    async with _db_lock:
        return dict(_store.get("ad_sniper_settings", {}).get(str(user_id), {"enabled": False, "screenshots": False}))


CLI_USER_ID = 0


def _input(prompt: str) -> str:
    return input(prompt).strip()


async def run_cli():
    await db_init()
    data_path = _store_path_abs()
    print(f"Data (accounts, configs, sniper) is saved to: {data_path}")
    posting_task = None
    sniper_task = asyncio.create_task(ad_sniper_polling_loop())
    while True:
        print()
        print("1. Link Rolimons account (verify)")
        print("2. Add trade config (offer / request items)")
        print("3. List or delete configs")
        print("4. Set posting delay (minutes)")
        print("5. Start auto-posting")
        print("6. Stop auto-posting")
        print("7. Post one ad now")
        print("8. Refresh inventory")
        print("9. Ad Sniper (track items, webhook, screenshots)")
        print("10. Exit")
        choice = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Choice (1-10): "))
        if choice == "1":
            username = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Roblox username: "))
            if not username:
                continue
            roblox_id, resolved_name = await get_roblox_user_id(username)
            if not roblox_id:
                print("User not found.")
                continue
            name = resolved_name or username
            phrase = await get_rolimons_phrase(roblox_id)
            if not phrase:
                print("Could not get verification code. Try again later.")
                continue
            print()
            print("Put this code in your Roblox profile About section:")
            print(phrase)
            print()
            await asyncio.get_event_loop().run_in_executor(None, lambda: _input("After pasting the code, press Enter here: "))
            ok, roli_v, roli_d = await verify_phrase_and_get_cookies(roblox_id, phrase)
            if not ok or not roli_v or not roli_d:
                print("Verification failed. Make sure the code is in your About and try again.")
                continue
            success, err = await add_account(CLI_USER_ID, roblox_id, name, roli_v, roli_d)
            if not success:
                print(f"Failed to link: {err}")
                continue
            inv = await fetch_player_assets(roblox_id)
            await save_inventory(CLI_USER_ID, roblox_id, inv)
            print(f"Linked {name} ({roblox_id}). Inventory: {len(inv)} items.")
            print(f"Saved to {_store_path_abs()}")
        elif choice == "2":
            user = await get_user_verification(CLI_USER_ID)
            if not user:
                print("Link an account first (option 1).")
                continue
            offer_raw = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Offer items (names, acronyms, or IDs, comma-separated): "))
            request_raw = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Request items (names, acronyms, or IDs, comma-separated): "))
            tags_raw = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: _input("Request tags (comma-separated; e.g. rares, demand, adds, upgrade, downgrade, any, rap, wishlist, robux, projecteds — or leave blank): "),
            )
            robux_raw = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Offer Robux (number or leave blank): "))
            offer_ids, offer_fail = await resolve_item_inputs(offer_raw)
            request_ids, request_fail = await resolve_item_inputs(request_raw)
            if offer_fail or request_fail:
                if offer_fail:
                    print(f"Offer not found: {', '.join(offer_fail)}")
                if request_fail:
                    print(f"Request not found: {', '.join(request_fail)}")
                continue
            if not offer_ids or not request_ids:
                print("Need at least one offer and one request item.")
                continue
            tags, invalid_tags = parse_request_tags(tags_raw)
            if invalid_tags:
                print(f"Invalid tags ignored: {', '.join(invalid_tags)}. Valid: {', '.join(VALID_REQUEST_TAGS)}")
            robux = None
            if robux_raw:
                try:
                    robux = int(robux_raw)
                except ValueError:
                    pass
            ok, msg = await save_config(CLI_USER_ID, user["roblox_user_id"], offer_ids, request_ids, tags, robux)
            print(msg)
        elif choice == "3":
            user = await get_user_verification(CLI_USER_ID)
            if not user:
                print("Link an account first (option 1).")
                continue
            configs = await get_user_configs(CLI_USER_ID, user["roblox_user_id"])
            if not configs:
                print("No configs saved. Add one with option 2.")
                continue
            print()
            for c in configs:
                tags_str = ", ".join(c.get("request_tags") or []) or "none"
                robux_str = str(c.get("robux_offer") or 0)
                print(f"  #{c['config_id']}: offer {len(c.get('offer_items') or [])} items, request {len(c.get('request_items') or [])} items, tags [{tags_str}], robux {robux_str}")
            print()
            del_raw = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Enter config number to delete (or Enter to go back): "))
            if not del_raw:
                continue
            try:
                cid = int(del_raw)
            except ValueError:
                print("Enter a number.")
                continue
            if await delete_config(CLI_USER_ID, user["roblox_user_id"], cid):
                print(f"Config #{cid} deleted.")
            else:
                print(f"No config #{cid} found.")
        elif choice == "4":
            user = await get_user_verification(CLI_USER_ID)
            if not user:
                print("Link an account first (option 1).")
                continue
            raw = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Delay between posts (minutes, e.g. 20): "))
            try:
                mins = int(raw) if raw else 20
                mins = max(15, min(120, mins))
            except ValueError:
                mins = 20
            await update_posting_delay(CLI_USER_ID, mins)
            print(f"Posting delay set to {mins} minutes.")
        elif choice == "5":
            user = await get_user_verification(CLI_USER_ID)
            if not user:
                print("Link an account first (option 1).")
                continue
            await set_auto_posting(CLI_USER_ID, True)
            if posting_task is None or posting_task.done():
                posting_task = asyncio.create_task(auto_posting_loop())
            print("Auto-posting started. Use option 6 to stop.")
        elif choice == "6":
            await set_auto_posting(CLI_USER_ID, False)
            print("Auto-posting stopped.")
        elif choice == "7":
            user = await get_user_verification(CLI_USER_ID)
            if not user:
                print("Link an account first (option 1).")
                continue
            inv = await fetch_player_assets(user["roblox_user_id"])
            await save_inventory(CLI_USER_ID, user["roblox_user_id"], inv)
            ok = await post_trade_ad(CLI_USER_ID, user["roblox_user_id"], user)
            print("Posted one ad." if ok else "Post failed (check config and inventory).")
        elif choice == "8":
            user = await get_user_verification(CLI_USER_ID)
            if not user:
                print("Link an account first (option 1).")
                continue
            inv = await fetch_player_assets(user["roblox_user_id"])
            await save_inventory(CLI_USER_ID, user["roblox_user_id"], inv)
            print(f"Inventory refreshed: {len(inv)} items.")
        elif choice == "9":
            user = await get_user_verification(CLI_USER_ID)
            if not user:
                print("Link a Rolimons account first (option 1).")
                continue
            while True:
                st = await sniper_get_settings(CLI_USER_ID)
                tracked = await sniper_get_tracked(CLI_USER_ID)
                print()
                print("--- Ad Sniper ---")
                print(f"  Sniper: {'On' if st.get('enabled') else 'Off'}  |  Screenshots: {'On' if st.get('screenshots') else 'Off'}")
                print(f"  Tracked items: {len(tracked)}")
                print("  1. Track item (name/acronym/ID)")
                print("  2. Untrack item")
                print("  3. Enable Ad Sniper")
                print("  4. Disable Ad Sniper")
                print("  5. Enable screenshots in notifications")
                print("  6. Disable screenshots")
                print("  7. Set webhook URL (for all tracked items)")
                print("  8. Back to main menu")
                sub = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Choice (1-8): "))
                if sub == "1":
                    raw = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Item to track (name, acronym, or ID; e.g. Dominus, CF, 12345): "))
                    if not raw:
                        continue
                    iid = await lookup_item_id(raw)
                    if not iid:
                        print("Item not found.")
                        continue
                    web = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Webhook URL (optional, press Enter to skip): "))
                    ok, msg = await sniper_track_item(CLI_USER_ID, str(iid), web or None)
                    print(msg)
                elif sub == "2":
                    raw = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Item to untrack (name, acronym, or ID; e.g. Dominus, CF, 12345): "))
                    if not raw:
                        continue
                    iid = await lookup_item_id(raw)
                    if not iid:
                        print("Item not found.")
                        continue
                    if await sniper_untrack_item(CLI_USER_ID, str(iid)):
                        print("Untracked.")
                    else:
                        print("Not tracking that item.")
                elif sub == "3":
                    await sniper_set_enabled(CLI_USER_ID, True)
                    print("Ad Sniper enabled. Notifications will go to your webhook(s).")
                elif sub == "4":
                    await sniper_set_enabled(CLI_USER_ID, False)
                    print("Ad Sniper disabled.")
                elif sub == "5":
                    await sniper_set_screenshots(CLI_USER_ID, True)
                    print("Screenshots enabled (requires Pillow). Notifications will include an image.")
                elif sub == "6":
                    await sniper_set_screenshots(CLI_USER_ID, False)
                    print("Screenshots disabled.")
                elif sub == "7":
                    web = await asyncio.get_event_loop().run_in_executor(None, lambda: _input("Webhook URL: "))
                    if web:
                        async with _db_lock:
                            for t in _store["ad_sniper_tracked_items"]:
                                if t["user_id"] == CLI_USER_ID:
                                    t["webhook_url"] = web.strip()
                            await _save_store()
                        print("Webhook set for all tracked items.")
                    else:
                        print("Empty URL ignored.")
                elif sub == "8":
                    break
                else:
                    print("Enter 1-8.")
        elif choice == "10":
            print("Bye.")
            break
        else:
            print("Enter 1-10.")


def main():
    token = _get_token()
    if not token:
        try:
            prompt = input("Enter Discord bot token (optional; press Enter for CLI-only mode): ").strip()
            if prompt:
                if _save_token(prompt):
                    token = prompt
                    print(f"Token saved to {_token_file_abs()}")
                else:
                    token = prompt
        except (EOFError, KeyboardInterrupt):
            pass
    if token:
        bot.run(token)
    else:
        asyncio.run(run_cli())


if __name__ == "__main__":
    main()
