#!/usr/bin/env python3
"""
SMR-404: Island Boat Escape - Zero-Dependency LAN Server (Python 3 stdlib only)
Supports HTTP static files + RFC 6455 WebSockets + Multi-Room LAN Lobbies
Run: python server.py [port]
"""
import asyncio
import base64
import hashlib
import json
import os
import random
import socket
import struct
import sys
import webbrowser
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_args = [a for a in sys.argv[1:] if not a.startswith("--")]
AUTO_OPEN = "--open" in sys.argv[1:]
PORT = int(_args[0]) if _args else int(os.environ.get("PORT", "8080"))
ROOT = Path(__file__).resolve().parent
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC5B507"
UDP_PORT = 41234
SERVER_ID = f"PY-{random.randint(100000, 999999)}"
lan_peers = {}  # serverId -> {url, rooms, ts}

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}

clients = {}  # id -> Client
rooms = {}    # code -> Room dict
next_id = 1


def get_lan_urls():
    urls = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            urls.add(f"http://{ip}:{PORT}")
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                urls.add(f"http://{ip}:{PORT}")
    except Exception:
        pass
    return sorted(urls) if urls else [f"http://localhost:{PORT}"]


def encode_ws_frame(text: str, opcode: int = 0x1) -> bytes:
    payload = text.encode("utf-8") if isinstance(text, str) else text
    n = len(payload)
    if n < 126:
        header = bytes([0x80 | opcode, n])
    elif n < 65536:
        header = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        header = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return header + payload


class Client:
    def __init__(self, cid, reader, writer):
        self.id = cid
        self.reader = reader
        self.writer = writer
        self.room_code = None
        self.name = "Survivor"
        self.color = "#dc2626"
        self.team = "ally"

    async def send(self, obj):
        try:
            self.writer.write(encode_ws_frame(json.dumps(obj, ensure_ascii=False)))
            await self.writer.drain()
        except Exception:
            pass


def room_public(r):
    host = next((p for p in r["players"] if p["id"] == r["hostId"]), None)
    return {
        "code": r["code"],
        "name": r["name"],
        "hostId": r["hostId"],
        "hostName": host["name"] if host else "-",
        "difficulty": r["difficulty"],
        "botCount": r.get("botCount", 20),
        "allyCount": r.get("allyCount", r.get("botCount", 20)),
        "blueCount": r.get("blueCount", r.get("botCount", 20)),
        "allyMechCount": r.get("allyMechCount", 4),
        "blueMechCount": r.get("blueMechCount", 4),
        "allyTankCount": r.get("allyTankCount", 2),
        "blueTankCount": r.get("blueTankCount", 2),
        "status": r["status"],
        "maxPlayers": 8,
        "count": len(r["players"]),
        "players": [
            {"id": p["id"], "name": p["name"], "color": p["color"], "team": p.get("team", "ally"), "ready": p["ready"], "kills": p.get("kills", 0), "score": p.get("score", 0)}
            for p in r["players"]
        ],
    }


async def broadcast_room(r, obj, except_id=None):
    frame = encode_ws_frame(json.dumps(obj, ensure_ascii=False))
    for p in list(r["players"]):
        if p["id"] == except_id:
            continue
        c = clients.get(p["id"])
        if c:
            try:
                c.writer.write(frame)
                await c.writer.drain()
            except Exception:
                pass


def get_all_lan_rooms():
    my_urls = get_lan_urls()
    primary = my_urls[0] if my_urls else f"http://localhost:{PORT}"
    out = [{**room_public(r), "serverUrl": primary, "isLocal": True} for r in rooms.values()]
    now = asyncio.get_event_loop().time() if asyncio.get_event_loop().is_running() else 0
    for sid in list(lan_peers.keys()):
        peer = lan_peers[sid]
        if now - peer.get("ts", 0) > 14.0:
            lan_peers.pop(sid, None)
            continue
        for pr in peer.get("rooms", []):
            out.append({**pr, "serverUrl": peer["url"], "isLocal": False})
    return out


async def broadcast_rooms_list():
    lst = get_all_lan_rooms()
    frame = encode_ws_frame(json.dumps({"type": "rooms_list", "rooms": lst}, ensure_ascii=False))
    for c in list(clients.values()):
        if not c.room_code:
            try:
                c.writer.write(frame)
                await c.writer.drain()
            except Exception:
                pass


def gen_code():
    while True:
        code = str(random.randint(1000, 9999))
        if code not in rooms:
            return code


async def leave_room(c: Client):
    if not c.room_code:
        return
    r = rooms.get(c.room_code)
    c.room_code = None
    if not r:
        return
    r["players"] = [p for p in r["players"] if p["id"] != c.id]
    if not r["players"]:
        task = r.get("beaconTask")
        if task:
            task.cancel()
        rooms.pop(r["code"], None)
    else:
        if r["hostId"] == c.id:
            r["hostId"] = r["players"][0]["id"]
            await broadcast_room(r, {"type": "chat", "system": True, "text": f"{r['players'][0]['name']} เป็นหัวหน้าห้องแทนแล้ว"})
        await broadcast_room(r, {"type": "chat", "system": True, "text": f"{c.name} ออกจากห้อง"})
        await broadcast_room(r, {"type": "room_update", "room": room_public(r)})
    await c.send({"type": "room_left"})
    await broadcast_rooms_list()


async def beacon_countdown(r):
    try:
        while r["code"] in rooms and r["status"] == "playing" and r["beaconTimer"] > 0:
            await asyncio.sleep(1)
            r["beaconTimer"] = max(0, r["beaconTimer"] - 1)
            await broadcast_room(r, {"type": "beacon_state", "partIds": r["partIds"], "partsCollected": r["partsCollected"], "activated": True, "timer": r["beaconTimer"]})
    except asyncio.CancelledError:
        pass


async def handle_message(c: Client, msg: dict):
    t = msg.get("type")
    if t == "ping":
        await c.send({"type": "pong", "t": msg.get("t")})
        return
    if t in ("list_rooms", "discover_lan"):
        if t == "discover_lan":
            send_udp_discover()
        await c.send({"type": "rooms_list", "rooms": get_all_lan_rooms(), "lanUrls": get_lan_urls()})
        return
    if t == "create_room":
        await leave_room(c)
        c.name = str(msg.get("playerName") or "Player")[:16]
        c.color = str(msg.get("color") or "#dc2626")
        c.team = "blue" if msg.get("team") == "blue" else "ally"
        code = gen_code()
        diff = msg.get("difficulty", "normal")
        if diff not in ("easy", "normal", "hard"):
            diff = "normal"
        r = {
            "code": code,
            "name": str(msg.get("name") or "ห้องกู้ภัย")[:22],
            "hostId": c.id,
            "difficulty": diff,
            "allyCount": max(1, min(50, int(msg.get("allyCount") or msg.get("botCount") or 20))),
            "blueCount": max(1, min(50, int(msg.get("blueCount") or msg.get("botCount") or 20))),
            "allyMechCount": max(4, min(12, int(msg.get("allyMechCount") or 4))),
            "blueMechCount": max(4, min(12, int(msg.get("blueMechCount") or 4))),
            "allyTankCount": max(2, min(20, int(msg.get("allyTankCount") or 2))),
            "blueTankCount": max(2, min(20, int(msg.get("blueTankCount") or 2))),
            "botCount": max(1, min(50, int(msg.get("botCount") or msg.get("allyCount") or 20))),
            "status": "waiting",
            "seed": random.randint(1, 999999),
            "players": [{"id": c.id, "name": c.name, "color": c.color, "team": c.team, "ready": True, "kills": 0, "score": 0}],
            "loot": [],
            "partIds": [],
            "partsCollected": 0,
            "beaconActivated": False,
            "beaconTimer": 40,
            "beaconTask": None,
        }
        rooms[code] = r
        c.room_code = code
        await c.send({"type": "room_joined", "room": room_public(r), "selfId": c.id})
        await broadcast_rooms_list()
        return
    if t == "join_room":
        code = str(msg.get("roomCode") or "").strip()
        r = rooms.get(code)
        if not r:
            return await c.send({"type": "error", "message": f"ไม่พบรหัสห้อง {code}"})
        if len(r["players"]) >= 8:
            return await c.send({"type": "error", "message": "ห้องเต็มแล้ว (8/8)"})
        await leave_room(c)
        c.name = str(msg.get("playerName") or "Player")[:16]
        c.color = str(msg.get("color") or "#3b82f6")
        c.team = "blue" if msg.get("team") == "blue" else "ally"
        r["players"].append({"id": c.id, "name": c.name, "color": c.color, "team": c.team, "ready": r["status"] == "playing", "kills": 0, "score": 0})
        c.room_code = code
        await c.send({"type": "room_joined", "room": room_public(r), "selfId": c.id})
        await broadcast_room(r, {"type": "chat", "system": True, "text": f"{c.name} เข้าห้องแล้ว!"})
        await broadcast_room(r, {"type": "room_update", "room": room_public(r)})
        if r["status"] == "playing":
            await c.send({
                "type": "game_started", "seed": r["seed"], "difficulty": r["difficulty"],
                "botCount": r.get("botCount", 20), "allyCount": r.get("allyCount", 20), "blueCount": r.get("blueCount", 20), "allyMechCount": r.get("allyMechCount", 4), "blueMechCount": r.get("blueMechCount", 4), "allyTankCount": r.get("allyTankCount", 2), "blueTankCount": r.get("blueTankCount", 2),
                "players": [{"id": p["id"], "name": p["name"], "color": p["color"], "team": p.get("team", "ally")} for p in r["players"]],
            })
            if r.get("loot"):
                await c.send({"type": "loot_state", "items": r["loot"]})
        await broadcast_rooms_list()
        return
    if t == "leave_room":
        await leave_room(c)
        return

    r = rooms.get(c.room_code) if c.room_code else None
    if not r:
        return

    if t == "set_ready":
        for p in r["players"]:
            if p["id"] == c.id:
                p["ready"] = bool(msg.get("ready"))
        await broadcast_room(r, {"type": "room_update", "room": room_public(r)})
    elif t == "set_team":
        nt = "blue" if msg.get("team") == "blue" else "ally"
        c.team = nt
        for p in r["players"]:
            if p["id"] == c.id:
                p["team"] = nt
                if msg.get("color"):
                    p["color"] = str(msg.get("color"))
                    c.color = p["color"]
        await broadcast_room(r, {"type": "room_update", "room": room_public(r)})
    elif t == "set_team_counts" and r["hostId"] == c.id:
        r["allyCount"] = max(1, min(50, int(msg.get("allyCount") or r.get("allyCount", 20))))
        r["blueCount"] = max(1, min(50, int(msg.get("blueCount") or r.get("blueCount", 20))))
        r["botCount"] = max(r["allyCount"], r["blueCount"])
        if msg.get("allyMechCount") is not None:
            r["allyMechCount"] = max(4, min(12, int(msg.get("allyMechCount") or 4)))
        if msg.get("blueMechCount") is not None:
            r["blueMechCount"] = max(4, min(12, int(msg.get("blueMechCount") or 4)))
        if msg.get("allyTankCount") is not None:
            r["allyTankCount"] = max(2, min(20, int(msg.get("allyTankCount") or 2)))
        if msg.get("blueTankCount") is not None:
            r["blueTankCount"] = max(2, min(20, int(msg.get("blueTankCount") or 2)))
        await broadcast_room(r, {"type": "room_update", "room": room_public(r)})
        await broadcast_rooms_list()
    elif t == "chat":
        txt = str(msg.get("text") or "").strip()[:140]
        if txt:
            await broadcast_room(r, {"type": "chat", "id": c.id, "name": c.name, "color": c.color, "text": txt})
    elif t == "start_game" and r["hostId"] == c.id:
        r["status"] = "playing"
        r["seed"] = random.randint(1, 999999)
        r["loot"] = []
        r["partIds"] = []
        r["partsCollected"] = 0
        r["beaconActivated"] = False
        r["beaconTimer"] = 40
        if r.get("beaconTask"):
            r["beaconTask"].cancel()
        for p in r["players"]:
            p["kills"] = 0
            p["score"] = 0
        await broadcast_room(r, {
            "type": "game_started",
            "seed": r["seed"],
            "difficulty": r["difficulty"],
        "botCount": r.get("botCount", 20),
        "allyCount": r.get("allyCount", r.get("botCount", 20)),
        "blueCount": r.get("blueCount", r.get("botCount", 20)),
        "allyMechCount": r.get("allyMechCount", 4),
        "blueMechCount": r.get("blueMechCount", 4),
        "allyTankCount": r.get("allyTankCount", 2),
        "blueTankCount": r.get("blueTankCount", 2),
            "players": [{"id": p["id"], "name": p["name"], "color": p["color"], "team": p.get("team", "ally")} for p in r["players"]],
        })
        await broadcast_rooms_list()
    elif t == "restart_room" and r["hostId"] == c.id:
        r["status"] = "waiting"
        if r.get("beaconTask"):
            r["beaconTask"].cancel()
        await broadcast_room(r, {"type": "room_joined", "room": room_public(r)})
        await broadcast_rooms_list()
    elif t == "loot_init" and r["hostId"] == c.id:
        r["loot"] = list(msg.get("items") or [])
        await broadcast_room(r, {"type": "loot_state", "items": r["loot"]})
    elif t == "loot_spawn":
        added = list(msg.get("items") or [])
        r["loot"].extend(added)
        await broadcast_room(r, {"type": "loot_added", "items": added}, except_id=c.id)
    elif t == "loot_pickup":
        lid = msg.get("lootId")
        for idx, it in enumerate(r["loot"]):
            if it.get("id") == lid:
                item = it if it.get("armory") else r["loot"].pop(idx)
                await broadcast_room(r, {"type": "loot_taken", "lootId": lid, "armory": bool(it.get("armory")), "playerId": c.id, "playerName": c.name})
                if item.get("type") in ("boat_part", "beacon_part"):
                    pid = item.get("partIndex") or (len(r["partIds"]) + 1)
                    if pid not in r["partIds"]:
                        r["partIds"].append(pid)
                    r["partsCollected"] = len(r["partIds"])
                    await broadcast_room(r, {"type": "beacon_state", "partIds": r["partIds"], "partsCollected": r["partsCollected"], "activated": r["beaconActivated"], "timer": r["beaconTimer"]})
                break
    elif t == "beacon_activate":
        if r["partsCollected"] >= 8 and not r["beaconActivated"]:
            r["beaconActivated"] = True
            r["beaconTimer"] = 40
            await broadcast_room(r, {"type": "beacon_state", "partIds": r["partIds"], "partsCollected": r["partsCollected"], "activated": True, "timer": 40})
            r["beaconTask"] = asyncio.create_task(beacon_countdown(r))
    elif t == "player_state":
        await broadcast_room(r, {"type": "player_state", "id": c.id, "state": msg.get("state")}, except_id=c.id)
    elif t == "player_shoot":
        await broadcast_room(r, {"type": "player_shoot", "id": c.id, "origin": msg.get("origin"), "dir": msg.get("dir"), "weaponId": msg.get("weaponId"), "hitPoint": msg.get("hitPoint")}, except_id=c.id)
    elif t == "player_damage":
        await broadcast_room(r, {"type": "player_damage", "targetId": msg.get("targetId"), "amount": msg.get("amount"), "fromPos": msg.get("fromPos")})
    elif t == "player_revive":
        await broadcast_room(r, {"type": "player_revived", "targetId": msg.get("targetId"), "byId": c.id, "byName": c.name})
    elif t == "monsters_sync" and r["hostId"] == c.id:
        await broadcast_room(r, {"type": "monsters_sync", "wave": msg.get("wave"), "waveTimer": msg.get("waveTimer"), "monsters": msg.get("monsters")}, except_id=c.id)
    elif t == "monster_hit":
        await broadcast_room(r, {"type": "monster_hit", "monsterId": msg.get("monsterId"), "damage": msg.get("damage"), "headshot": msg.get("headshot"), "attackerId": c.id, "knockDir": msg.get("knockDir")})
    elif t == "monster_killed":
        kid = msg.get("killerId")
        kp = next((p for p in r["players"] if p["id"] == kid), None)
        if kp:
            kp["kills"] = kp.get("kills", 0) + 1
            kp["score"] = kp.get("score", 0) + int(msg.get("score") or 100)
        await broadcast_room(r, {
            "type": "monster_killed", "monsterId": msg.get("monsterId"), "killerId": kid,
            "killerName": kp["name"] if kp else c.name, "monsterType": msg.get("monsterType"),
            "score": msg.get("score"), "pos": msg.get("pos"),
        }, except_id=c.id)
    elif t == "acid_spawn":
        await broadcast_room(r, {"type": "acid_spawn", "pos": msg.get("pos"), "vel": msg.get("vel"), "dmg": msg.get("dmg")}, except_id=c.id)
    elif t == "bots_sync" and r["hostId"] == c.id:
        await broadcast_room(r, {"type": "bots_sync", "bots": msg.get("bots")}, except_id=c.id)
    elif t == "bot_hit":
        await broadcast_room(r, {"type": "bot_hit", "botId": msg.get("botId"), "damage": msg.get("damage"), "headshot": msg.get("headshot"), "attackerTeam": msg.get("attackerTeam", c.team), "attackerId": c.id})
    elif t == "team_state" and r["hostId"] == c.id:
        await broadcast_room(r, {"type": "team_state", "allyParts": msg.get("allyParts"), "blueParts": msg.get("blueParts"), "launchTeam": msg.get("launchTeam"), "launchDock": msg.get("launchDock"), "launchTimer": msg.get("launchTimer"), "allyKills": msg.get("allyKills", 0), "blueKills": msg.get("blueKills", 0), "brokenMt": msg.get("brokenMt") or [], "redZone": msg.get("redZone"), "redZones": msg.get("redZones"), "teamPings": msg.get("teamPings"), "bossState": msg.get("bossState")}, except_id=c.id)
    elif t == "player_died":
        await broadcast_room(r, {"type": "player_died", "id": c.id, "name": c.name, "fromTeam": msg.get("fromTeam", c.team)})
    elif t == "dock_launch_req":
        await broadcast_room(r, {"type": "dock_launch_req", "dockId": msg.get("dockId"), "team": msg.get("team", c.team), "byId": c.id})
    elif t == "grenade_throw":
        await broadcast_room(r, {"type": "grenade_throw", "id": c.id, "pos": msg.get("pos"), "vel": msg.get("vel"), "ownerTeam": msg.get("ownerTeam", "ally"), "impact": bool(msg.get("impact")), "isRocket": bool(msg.get("isRocket")), "isTankShell": bool(msg.get("isTankShell")), "blastR": msg.get("blastR") or 0, "shellDmg": msg.get("shellDmg") or 0, "mtDmg": msg.get("mtDmg") or 0, "isArtillery": bool(msg.get("isArtillery")), "isAirBomb": bool(msg.get("isAirBomb"))}, except_id=c.id)
    elif t == "prop_destroy":
        await broadcast_room(r, {"type": "prop_destroy", "propId": msg.get("propId")}, except_id=c.id)
    elif t == "tanks_sync" and r["hostId"] == c.id:
        await broadcast_room(r, {"type": "tanks_sync", "tanks": msg.get("tanks"), "tankTimer": msg.get("tankTimer")}, except_id=c.id)
    elif t == "tanks_req":
        await broadcast_room(r, {"type": "tanks_req", "fromId": c.id}, except_id=c.id)
    elif t == "tank_hit":
        await broadcast_room(r, {"type": "tank_hit", "tankId": msg.get("tankId"), "damage": msg.get("damage"), "explosive": bool(msg.get("explosive")), "attackerTeam": msg.get("attackerTeam", c.team), "attackerId": c.id})
    elif t == "airdrops_sync" and r["hostId"] == c.id:
        await broadcast_room(r, {"type": "airdrops_sync", "airdrops": msg.get("airdrops"), "cargoPlanes": msg.get("cargoPlanes")}, except_id=c.id)
    elif t == "airdrop_open":
        await broadcast_room(r, {"type": "airdrop_open", "dropId": msg.get("dropId"), "playerId": c.id, "playerName": c.name})
    elif t == "tank_enter":
        await broadcast_room(r, {"type": "tank_enter", "tankId": msg.get("tankId"), "playerId": c.id, "playerName": c.name, "team": msg.get("team", c.team)})
    elif t == "tank_exit":
        await broadcast_room(r, {"type": "tank_exit", "tankId": msg.get("tankId"), "playerId": c.id})
    elif t == "tank_drive":
        await broadcast_room(r, {"type": "tank_drive", "tankId": msg.get("tankId"), "playerId": c.id, "playerName": c.name, "team": msg.get("team", c.team), "baseTeam": msg.get("baseTeam", c.team), "spotIdx": msg.get("spotIdx"), "mechType": msg.get("mechType") or "optimus", "x": msg.get("x"), "y": msg.get("y"), "z": msg.get("z"), "yaw": msg.get("yaw"), "turretYaw": msg.get("turretYaw"), "lean": msg.get("lean", 0), "walkPhase": msg.get("walkPhase", 0), "aimPitch": msg.get("aimPitch", 0), "hp": msg.get("hp"), "maxHp": msg.get("maxHp"), "moving": bool(msg.get("moving"))}, except_id=c.id)
    elif t == "turret_shoot":
        await broadcast_room(r, {"type": "turret_shoot", "from": msg.get("from"), "to": msg.get("to"), "team": msg.get("team")}, except_id=c.id)
    elif t == "redzone_event" and r["hostId"] == c.id:
        await broadcast_room(r, {"type": "redzone_event", "team": msg.get("team", "ally"), "callerName": msg.get("callerName") or "", "redZone": msg.get("redZone"), "poi": msg.get("poi") or ""}, except_id=c.id)
    elif t == "redzone_call":
        await broadcast_room(r, {"type": "redzone_call", "team": msg.get("team") or c.team, "x": msg.get("x"), "z": msg.get("z"), "playerId": c.id, "playerName": c.name}, except_id=c.id)
    elif t == "team_ping":
        await broadcast_room(r, {"type": "team_ping", "team": msg.get("team") or c.team, "id": msg.get("id"), "x": msg.get("x"), "y": msg.get("y"), "z": msg.get("z"), "callerName": c.name, "clear": bool(msg.get("clear"))}, except_id=c.id)
    elif t == "boss_spawn" and r["hostId"] == c.id:
        await broadcast_room(r, {"type": "boss_spawn", "team": msg.get("team", "ally"), "bossNum": msg.get("bossNum", 1)}, except_id=c.id)
    elif t == "boss_laser" and r["hostId"] == c.id:
        await broadcast_room(r, {"type": "boss_laser", "from": msg.get("from"), "to": msg.get("to"), "team": msg.get("team", "ally")}, except_id=c.id)
    elif t == "wave_revive":
        await broadcast_room(r, {"type": "wave_revive"})
    elif t == "game_over":
        r["status"] = "ended"
        if r.get("beaconTask"):
            r["beaconTask"].cancel()
        await broadcast_room(r, {"type": "game_over", "victory": msg.get("victory"), "winnerTeam": msg.get("winnerTeam"), "reason": msg.get("reason"), "partsCollected": msg.get("partsCollected", r["partsCollected"]), "wave": msg.get("wave"), "players": msg.get("players")})


async def handle_ws(reader, writer, headers):
    global next_id
    key = headers.get("sec-websocket-key")
    if not key:
        writer.close()
        return
    accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("utf-8")).digest()).decode("utf-8")
    resp = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
    )
    writer.write(resp.encode("utf-8"))
    await writer.drain()

    cid = f"P{next_id}"
    next_id += 1
    client = Client(cid, reader, writer)
    clients[cid] = client
    await client.send({"type": "welcome", "id": cid, "lanUrls": get_lan_urls()})

    try:
        while True:
            hdr = await reader.readexactly(2)
            b0, b1 = hdr[0], hdr[1]
            opcode = b0 & 0x0F
            masked = (b1 & 0x80) != 0
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", await reader.readexactly(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await reader.readexactly(8))[0]
            if length > 2 * 1024 * 1024:
                break
            mask = await reader.readexactly(4) if masked else b""
            data = await reader.readexactly(length) if length else b""
            if masked:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 8:
                break
            elif opcode == 9:
                writer.write(encode_ws_frame(data, opcode=0xA))
                await writer.drain()
            elif opcode == 1:
                try:
                    msg = json.loads(data.decode("utf-8"))
                    await handle_message(client, msg)
                except Exception:
                    pass
    except (asyncio.IncompleteReadError, ConnectionError, OSError):
        pass
    finally:
        await leave_room(client)
        clients.pop(cid, None)
        try:
            writer.close()
        except Exception:
            pass


async def handle_conn(reader, writer):
    try:
        raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    except Exception:
        writer.close()
        return
    lines = raw.decode("latin-1", errors="ignore").split("\r\n")
    if not lines:
        writer.close()
        return
    parts = lines[0].split()
    if len(parts) < 2:
        writer.close()
        return
    req_path = parts[1].split("?")[0]
    headers = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    if headers.get("upgrade", "").lower() == "websocket":
        await handle_ws(reader, writer, headers)
        return

    if req_path == "/favicon.ico":
        writer.write(b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    if req_path == "/api/rooms":
        payload = json.dumps({
            "ok": True,
            "app": "SMR_ISLAND_ESCAPE",
            "serverId": SERVER_ID,
            "port": PORT,
            "lanUrls": get_lan_urls(),
            "rooms": get_all_lan_rooms(),
        }, ensure_ascii=False).encode("utf-8")
        head = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Cache-Control: no-cache\r\n"
            f"Content-Length: {len(payload)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("utf-8")
        writer.write(head + payload)
        await writer.drain()
        writer.close()
        return
    if req_path == "/":
        req_path = "/index.html"
    # Strict static whitelist
    allowed = req_path == "/index.html" or req_path.startswith("/css/") or req_path.startswith("/js/")
    if not allowed or ".." in req_path:
        writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\n\r\nNot Found")
        await writer.drain()
        writer.close()
        return
    fp = ROOT / req_path.lstrip("/")
    if not fp.is_file():
        writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\n\r\nNot Found")
        await writer.drain()
        writer.close()
        return
    body = fp.read_bytes()
    ctype = MIME.get(fp.suffix.lower(), "application/octet-stream")
    head = (
        "HTTP/1.1 200 OK\r\n"
        f"Content-Type: {ctype}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-cache\r\n"
        "Connection: close\r\n\r\n"
    ).encode("utf-8")
    writer.write(head + body)
    await writer.drain()
    writer.close()


udp_transport = None


def send_udp_beacon(target_ip="255.255.255.255"):
    if not udp_transport:
        return
    try:
        my_urls = get_lan_urls()
        data = json.dumps({
            "app": "SMR_ISLAND_ESCAPE",
            "kind": "beacon",
            "serverId": SERVER_ID,
            "port": PORT,
            "url": my_urls[0] if my_urls else f"http://localhost:{PORT}",
            "rooms": [room_public(r) for r in rooms.values()],
        }, ensure_ascii=False).encode("utf-8")
        udp_transport.sendto(data, (target_ip, UDP_PORT))
    except Exception:
        pass


def send_udp_discover():
    if not udp_transport:
        return
    try:
        data = json.dumps({"app": "SMR_ISLAND_ESCAPE", "kind": "discover", "serverId": SERVER_ID}).encode("utf-8")
        udp_transport.sendto(data, ("255.255.255.255", UDP_PORT))
    except Exception:
        pass
    send_udp_beacon("255.255.255.255")


class LanUdpProtocol(asyncio.DatagramProtocol):
    def datagram_received(self, data, addr):
        try:
            m = json.loads(data.decode("utf-8"))
            if m.get("app") != "SMR_ISLAND_ESCAPE" or m.get("serverId") == SERVER_ID:
                return
            if m.get("kind") == "discover":
                send_udp_beacon(addr[0])
            elif m.get("kind") == "beacon":
                url = f"http://{addr[0]}:{m.get('port', 8080)}"
                lan_peers[m["serverId"]] = {
                    "url": url,
                    "rooms": m.get("rooms") or [],
                    "ts": asyncio.get_event_loop().time(),
                }
                asyncio.create_task(broadcast_rooms_list())
        except Exception:
            pass


async def udp_beacon_loop():
    while True:
        send_udp_beacon("255.255.255.255")
        await asyncio.sleep(3.5)


async def main():
    global udp_transport
    loop = asyncio.get_running_loop()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except Exception:
                pass
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind(("0.0.0.0", UDP_PORT))
        udp_transport, _ = await loop.create_datagram_endpoint(lambda: LanUdpProtocol(), sock=s)
        send_udp_discover()
        asyncio.create_task(udp_beacon_loop())
    except Exception:
        udp_transport = None
    global PORT
    candidate_ports = [PORT] + [p for p in (8080, 8081, 8082, 8088, 3000, 8888, 9090) if p != PORT]
    srv = None
    last_err = None
    for cand in candidate_ports:
        try:
            srv = await asyncio.start_server(handle_conn, "0.0.0.0", cand)
            PORT = cand
            break
        except OSError as e:
            last_err = e
            print(f"[!] Port {cand} unavailable ({e}), trying next port...")
    if srv is None:
        raise RuntimeError(f"Could not bind any LAN port: {last_err}")

    print("==================================================")
    print("  SMR-404: ISLAND BOAT ESCAPE - LAN SERVER READY (PY)")
    print("==================================================")
    print(f"  This PC:       http://localhost:{PORT}")
    for u in get_lan_urls():
        print(f"  Friends (LAN): {u}")
    print("  Keep this window open while playing. Press Ctrl+C to stop.")
    print("==================================================")
    sys.stdout.flush()
    if AUTO_OPEN:
        try:
            webbrowser.open(f"http://localhost:{PORT}")
        except Exception:
            pass
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nServer stopped.")
