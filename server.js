/**
 * SMR-404: Island Boat Escape - Zero-Dependency LAN Server (Node.js)
 * Built-in modules only: http, fs, path, crypto, os
 * Run: node server.js [port]
 */
"use strict";

const http = require("http");
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const os = require("os");
const dgram = require("dgram");
const { exec } = require("child_process");

const _args = process.argv.slice(2).filter((a) => !a.startsWith("--"));
const AUTO_OPEN = process.argv.slice(2).includes("--open");
let PORT = parseInt(_args[0] || process.env.PORT || "8080", 10);
const ROOT = __dirname;
const WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC5B507";
const UDP_PORT = 41234;
const SERVER_ID = "SRV-" + Math.random().toString(36).slice(2, 8).toUpperCase();
const lanPeers = new Map(); // serverId -> { serverId, urls, rooms, updatedAt }

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
  ".txt": "text/plain; charset=utf-8",
};

const clients = new Map(); // id -> { id, socket, roomCode, name, color }
const rooms = new Map();   // code -> room
let nextClientId = 1;

function getLanUrls() {
  const urls = [];
  const nets = os.networkInterfaces();
  for (const name of Object.keys(nets)) {
    for (const ni of nets[name]) {
      if (ni.family === "IPv4" && !ni.internal) {
        urls.push(`http://${ni.address}:${PORT}`);
      }
    }
  }
  return urls.length ? urls : [`http://localhost:${PORT}`];
}

// --- RFC 6455 WebSocket Framing ---
function encodeWsFrame(str) {
  const payload = Buffer.from(str, "utf8");
  const len = payload.length;
  let header;
  if (len < 126) {
    header = Buffer.alloc(2);
    header[0] = 0x81;
    header[1] = len;
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x81;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x81;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payload]);
}

function send(client, obj) {
  if (!client || !client.socket || client.socket.destroyed) return;
  try {
    client.socket.write(encodeWsFrame(JSON.stringify(obj)));
  } catch (_) {}
}

function broadcastRoom(room, obj, exceptId) {
  const frame = encodeWsFrame(JSON.stringify(obj));
  for (const p of room.players) {
    if (p.id === exceptId) continue;
    const c = clients.get(p.id);
    if (c && c.socket && !c.socket.destroyed) {
      try { c.socket.write(frame); } catch (_) {}
    }
  }
}

function roomPublic(r) {
  const host = r.players.find((p) => p.id === r.hostId);
  return {
    code: r.code,
    name: r.name,
    hostId: r.hostId,
    hostName: host ? host.name : "-",
    difficulty: r.difficulty,
    botCount: r.botCount || 20,
    allyCount: r.allyCount || r.botCount || 20,
    blueCount: r.blueCount || r.botCount || 20,
    allyMechCount: r.allyMechCount || 4,
    blueMechCount: r.blueMechCount || 4,
    allyTankCount: r.allyTankCount || 2,
    blueTankCount: r.blueTankCount || 2,
    status: r.status,
    maxPlayers: 8,
    count: r.players.length,
    players: r.players.map((p) => ({
      id: p.id, name: p.name, color: p.color, team: p.team || "ally", ready: p.ready,
      kills: p.kills || 0, score: p.score || 0
    })),
  };
}

function getAllLanRooms() {
  const myUrls = getLanUrls();
  const primaryUrl = myUrls[0] || `http://localhost:${PORT}`;
  const localRooms = Array.from(rooms.values()).map((r) => ({ ...roomPublic(r), serverUrl: primaryUrl, isLocal: true }));
  const now = Date.now();
  const peerRooms = [];
  for (const [sid, peer] of lanPeers.entries()) {
    if (now - peer.updatedAt > 14000) { lanPeers.delete(sid); continue; }
    for (const pr of (peer.rooms || [])) {
      peerRooms.push({ ...pr, serverUrl: peer.url, isLocal: false });
    }
  }
  return localRooms.concat(peerRooms);
}

function broadcastRoomsList() {
  const list = getAllLanRooms();
  const frame = encodeWsFrame(JSON.stringify({ type: "rooms_list", rooms: list }));
  for (const c of clients.values()) {
    if (!c.roomCode && c.socket && !c.socket.destroyed) {
      try { c.socket.write(frame); } catch (_) {}
    }
  }
}

function genCode() {
  let code;
  do { code = String(Math.floor(1000 + Math.random() * 9000)); } while (rooms.has(code));
  return code;
}

function leaveRoom(client) {
  if (!client.roomCode) return;
  const r = rooms.get(client.roomCode);
  client.roomCode = null;
  if (!r) return;
  r.players = r.players.filter((p) => p.id !== client.id);
  if (r.players.length === 0) {
    if (r.beaconIv) clearInterval(r.beaconIv);
    rooms.delete(r.code);
  } else {
    if (r.hostId === client.id) {
      r.hostId = r.players[0].id;
      broadcastRoom(r, { type: "chat", system: true, text: `${r.players[0].name} เป็นหัวหน้าห้องแทนแล้ว` });
    }
    broadcastRoom(r, { type: "chat", system: true, text: `${client.name} ออกจากห้อง` });
    broadcastRoom(r, { type: "room_update", room: roomPublic(r) });
  }
  send(client, { type: "room_left" });
  broadcastRoomsList();
}

function handleMessage(client, msg) {
  const t = msg.type;
  if (t === "ping") {
    send(client, { type: "pong", t: msg.t });
    return;
  }
  if (t === "list_rooms" || t === "discover_lan") {
    if (t === "discover_lan" && typeof sendUdpDiscover === "function") sendUdpDiscover();
    send(client, { type: "rooms_list", rooms: getAllLanRooms(), lanUrls: getLanUrls() });
    return;
  }
  if (t === "create_room") {
    leaveRoom(client);
    client.name = String(msg.playerName || "Player").slice(0, 16);
    client.color = String(msg.color || "#dc2626");
    client.team = msg.team === "blue" ? "blue" : "ally";
    const code = genCode();
    const room = {
      code,
      name: String(msg.name || "ห้องกู้ภัย").slice(0, 22),
      hostId: client.id,
      difficulty: ["easy", "normal", "hard"].includes(msg.difficulty) ? msg.difficulty : "normal",
      allyCount: Math.max(1, Math.min(50, parseInt(msg.allyCount || msg.botCount || 20, 10) || 20)),
      blueCount: Math.max(1, Math.min(50, parseInt(msg.blueCount || msg.botCount || 20, 10) || 20)),
      allyMechCount: Math.max(4, Math.min(12, parseInt(msg.allyMechCount || 4, 10) || 4)),
      blueMechCount: Math.max(4, Math.min(12, parseInt(msg.blueMechCount || 4, 10) || 4)),
      allyTankCount: Math.max(2, Math.min(20, parseInt(msg.allyTankCount || 2, 10) || 2)),
      blueTankCount: Math.max(2, Math.min(20, parseInt(msg.blueTankCount || 2, 10) || 2)),
      botCount: Math.max(1, Math.min(50, parseInt(msg.botCount || msg.allyCount || 20, 10) || 20)),
      status: "waiting",
      seed: Math.floor(Math.random() * 999999),
      players: [{ id: client.id, name: client.name, color: client.color, team: client.team, ready: true, kills: 0, score: 0 }],
      loot: [],
      partIds: [],
      partsCollected: 0,
      beaconActivated: false,
      beaconTimer: 40,
      beaconIv: null,
    };
    rooms.set(code, room);
    client.roomCode = code;
    send(client, { type: "room_joined", room: roomPublic(room), selfId: client.id });
    broadcastRoomsList();
    return;
  }
  if (t === "join_room") {
    const code = String(msg.roomCode || "").trim();
    const r = rooms.get(code);
    if (!r) return send(client, { type: "error", message: "ไม่พบรหัสห้อง " + code });
    if (r.players.length >= 8) return send(client, { type: "error", message: "ห้องเต็มแล้ว (8/8)" });
    leaveRoom(client);
    client.name = String(msg.playerName || "Player").slice(0, 16);
    client.color = String(msg.color || "#3b82f6");
    client.team = msg.team === "blue" ? "blue" : "ally";
    r.players.push({ id: client.id, name: client.name, color: client.color, team: client.team, ready: r.status === "playing", kills: 0, score: 0 });
    client.roomCode = code;
    send(client, { type: "room_joined", room: roomPublic(r), selfId: client.id });
    broadcastRoom(r, { type: "chat", system: true, text: `${client.name} เข้าห้องแล้ว!` });
    broadcastRoom(r, { type: "room_update", room: roomPublic(r) });
    if (r.status === "playing") {
      send(client, {
        type: "game_started", seed: r.seed, difficulty: r.difficulty,
        botCount: r.botCount || 20, allyCount: r.allyCount || r.botCount || 20, blueCount: r.blueCount || r.botCount || 20,
    allyMechCount: r.allyMechCount || 4,
    blueMechCount: r.blueMechCount || 4,
    allyTankCount: r.allyTankCount || 2,
    blueTankCount: r.blueTankCount || 2,
        players: r.players.map((p) => ({ id: p.id, name: p.name, color: p.color, team: p.team || "ally" }))
      });
      if (r.loot && r.loot.length) send(client, { type: "loot_state", items: r.loot });
    }
    broadcastRoomsList();
    return;
  }
  if (t === "leave_room") {
    leaveRoom(client);
    return;
  }

  const r = client.roomCode ? rooms.get(client.roomCode) : null;
  if (!r) return;

  if (t === "set_ready") {
    const p = r.players.find((x) => x.id === client.id);
    if (p) p.ready = !!msg.ready;
    broadcastRoom(r, { type: "room_update", room: roomPublic(r) });
  } else if (t === "set_team") {
    const nt = msg.team === "blue" ? "blue" : "ally";
    client.team = nt;
    const p = r.players.find((x) => x.id === client.id);
    if (p) { p.team = nt; if (msg.color) { p.color = String(msg.color); client.color = p.color; } }
    broadcastRoom(r, { type: "room_update", room: roomPublic(r) });
  } else if (t === "set_team_counts" && r.hostId === client.id) {
    r.allyCount = Math.max(1, Math.min(50, parseInt(msg.allyCount, 10) || r.allyCount || 20));
    r.blueCount = Math.max(1, Math.min(50, parseInt(msg.blueCount, 10) || r.blueCount || 20));
    r.botCount = Math.max(r.allyCount, r.blueCount);
    if (msg.allyMechCount !== undefined) r.allyMechCount = Math.max(4, Math.min(12, parseInt(msg.allyMechCount, 10) || 4));
    if (msg.blueMechCount !== undefined) r.blueMechCount = Math.max(4, Math.min(12, parseInt(msg.blueMechCount, 10) || 4));
    if (msg.allyTankCount !== undefined) r.allyTankCount = Math.max(2, Math.min(20, parseInt(msg.allyTankCount, 10) || 2));
    if (msg.blueTankCount !== undefined) r.blueTankCount = Math.max(2, Math.min(20, parseInt(msg.blueTankCount, 10) || 2));
    broadcastRoom(r, { type: "room_update", room: roomPublic(r) });
    broadcastRoomsList();
  } else if (t === "chat") {
    const text = String(msg.text || "").trim().slice(0, 140);
    if (text) broadcastRoom(r, { type: "chat", id: client.id, name: client.name, color: client.color, text });
  } else if (t === "start_game" && r.hostId === client.id) {
    r.status = "playing";
    r.seed = Math.floor(Math.random() * 999999);
    r.loot = [];
    r.partIds = [];
    r.partsCollected = 0;
    r.beaconActivated = false;
    r.beaconTimer = 40;
    if (r.beaconIv) { clearInterval(r.beaconIv); r.beaconIv = null; }
    for (const p of r.players) { p.kills = 0; p.score = 0; }
    broadcastRoom(r, {
      type: "game_started",
      seed: r.seed,
      difficulty: r.difficulty,
    botCount: r.botCount || 20,
    allyCount: r.allyCount || r.botCount || 20,
    blueCount: r.blueCount || r.botCount || 20,
    allyMechCount: r.allyMechCount || 4,
    blueMechCount: r.blueMechCount || 4,
    allyTankCount: r.allyTankCount || 2,
    blueTankCount: r.blueTankCount || 2,
      players: r.players.map((p) => ({ id: p.id, name: p.name, color: p.color, team: p.team || "ally" })),
    });
    broadcastRoomsList();
  } else if (t === "restart_room" && r.hostId === client.id) {
    r.status = "waiting";
    if (r.beaconIv) { clearInterval(r.beaconIv); r.beaconIv = null; }
    broadcastRoom(r, { type: "room_joined", room: roomPublic(r) });
    broadcastRoomsList();
  } else if (t === "loot_init" && r.hostId === client.id) {
    r.loot = Array.isArray(msg.items) ? msg.items : [];
    broadcastRoom(r, { type: "loot_state", items: r.loot });
  } else if (t === "loot_spawn") {
    const added = Array.isArray(msg.items) ? msg.items : [];
    r.loot.push(...added);
    broadcastRoom(r, { type: "loot_added", items: added }, client.id);
  } else if (t === "loot_pickup") {
    const idx = r.loot.findIndex((i) => i.id === msg.lootId);
    if (idx >= 0) {
      const item = r.loot[idx].armory ? r.loot[idx] : r.loot.splice(idx, 1)[0];
      broadcastRoom(r, { type: "loot_taken", lootId: item.id, armory: !!item.armory, playerId: client.id, playerName: client.name });
      if (item.type === "boat_part" || item.type === "beacon_part") {
        const pid = item.partIndex || (r.partIds.length + 1);
        if (!r.partIds.includes(pid)) r.partIds.push(pid);
        r.partsCollected = r.partIds.length;
        broadcastRoom(r, { type: "beacon_state", partIds: r.partIds, partsCollected: r.partsCollected, activated: r.beaconActivated, timer: r.beaconTimer });
      }
    }
  } else if (t === "beacon_activate") {
    if (r.partsCollected >= 8 && !r.beaconActivated) {
      r.beaconActivated = true;
      r.beaconTimer = 40;
      broadcastRoom(r, { type: "beacon_state", partIds: r.partIds, partsCollected: r.partsCollected, activated: true, timer: r.beaconTimer });
      r.beaconIv = setInterval(() => {
        if (!rooms.has(r.code) || r.status !== "playing") { clearInterval(r.beaconIv); return; }
        r.beaconTimer = Math.max(0, r.beaconTimer - 1);
        broadcastRoom(r, { type: "beacon_state", partIds: r.partIds, partsCollected: r.partsCollected, activated: true, timer: r.beaconTimer });
        if (r.beaconTimer <= 0) clearInterval(r.beaconIv);
      }, 1000);
    }
  } else if (t === "player_state") {
    broadcastRoom(r, { type: "player_state", id: client.id, state: msg.state }, client.id);
  } else if (t === "player_shoot") {
    broadcastRoom(r, { type: "player_shoot", id: client.id, origin: msg.origin, dir: msg.dir, weaponId: msg.weaponId, hitPoint: msg.hitPoint }, client.id);
  } else if (t === "player_damage") {
    broadcastRoom(r, { type: "player_damage", targetId: msg.targetId, amount: msg.amount, fromPos: msg.fromPos });
  } else if (t === "player_revive") {
    broadcastRoom(r, { type: "player_revived", targetId: msg.targetId, byId: client.id, byName: client.name });
  } else if (t === "monsters_sync" && r.hostId === client.id) {
    broadcastRoom(r, { type: "monsters_sync", wave: msg.wave, waveTimer: msg.waveTimer, monsters: msg.monsters }, client.id);
  } else if (t === "monster_hit") {
    broadcastRoom(r, { type: "monster_hit", monsterId: msg.monsterId, damage: msg.damage, headshot: msg.headshot, attackerId: client.id, knockDir: msg.knockDir });
  } else if (t === "monster_killed") {
    const kp = r.players.find((p) => p.id === msg.killerId);
    if (kp) { kp.kills = (kp.kills || 0) + 1; kp.score = (kp.score || 0) + (msg.score || 100); }
    broadcastRoom(r, { type: "monster_killed", monsterId: msg.monsterId, killerId: msg.killerId, killerName: kp ? kp.name : client.name, monsterType: msg.monsterType, score: msg.score, pos: msg.pos }, client.id);
  } else if (t === "acid_spawn") {
    broadcastRoom(r, { type: "acid_spawn", pos: msg.pos, vel: msg.vel, dmg: msg.dmg }, client.id);
  } else if (t === "bots_sync" && r.hostId === client.id) {
    broadcastRoom(r, { type: "bots_sync", bots: msg.bots }, client.id);
  } else if (t === "bot_hit") {
    broadcastRoom(r, { type: "bot_hit", botId: msg.botId, damage: msg.damage, headshot: msg.headshot, attackerTeam: msg.attackerTeam || client.team || "ally", attackerId: client.id });
  } else if (t === "team_state" && r.hostId === client.id) {
    broadcastRoom(r, { type: "team_state", allyParts: msg.allyParts, blueParts: msg.blueParts, launchTeam: msg.launchTeam, launchDock: msg.launchDock, launchTimer: msg.launchTimer, allyKills: msg.allyKills || 0, blueKills: msg.blueKills || 0, brokenMt: msg.brokenMt || [], redZone: msg.redZone || null, redZones: msg.redZones || null, teamPings: msg.teamPings || null, bossState: msg.bossState || null }, client.id);
  } else if (t === "player_died") {
    broadcastRoom(r, { type: "player_died", id: client.id, name: client.name, fromTeam: msg.fromTeam || client.team || "ally" });
  } else if (t === "dock_launch_req") {
    broadcastRoom(r, { type: "dock_launch_req", dockId: msg.dockId, team: msg.team || client.team || "ally", byId: client.id });
  } else if (t === "grenade_throw") {
    broadcastRoom(r, { type: "grenade_throw", id: client.id, pos: msg.pos, vel: msg.vel, ownerTeam: msg.ownerTeam || "ally", impact: !!msg.impact, isRocket: !!msg.isRocket, isTankShell: !!msg.isTankShell, blastR: msg.blastR || 0, shellDmg: msg.shellDmg || 0, mtDmg: msg.mtDmg || 0, isArtillery: !!msg.isArtillery, isAirBomb: !!msg.isAirBomb }, client.id);
  } else if (t === "prop_destroy") {
  } else if (t === "tanks_sync" && r.hostId === client.id) {
    broadcastRoom(r, { type: "tanks_sync", tanks: msg.tanks, tankTimer: msg.tankTimer }, client.id);
  } else if (t === "tanks_req") {
    broadcastRoom(r, { type: "tanks_req", fromId: client.id }, client.id);
  } else if (t === "tank_hit") {
    broadcastRoom(r, { type: "tank_hit", tankId: msg.tankId, damage: msg.damage, explosive: !!msg.explosive, attackerTeam: msg.attackerTeam || client.team || "ally", attackerId: client.id });
  } else if (t === "airdrops_sync" && r.hostId === client.id) {
    broadcastRoom(r, { type: "airdrops_sync", airdrops: msg.airdrops, cargoPlanes: msg.cargoPlanes }, client.id);
  } else if (t === "airdrop_open") {
  } else if (t === "tank_enter") {
    broadcastRoom(r, { type: "tank_enter", tankId: msg.tankId, playerId: client.id, playerName: client.name, team: msg.team || client.team || "ally" });
  } else if (t === "tank_exit") {
    broadcastRoom(r, { type: "tank_exit", tankId: msg.tankId, playerId: client.id });
  } else if (t === "tank_drive") {
  } else if (t === "turret_shoot") {
  } else if (t === "redzone_event" && r.hostId === client.id) {
    broadcastRoom(r, { type: "redzone_event", team: msg.team || "ally", callerName: msg.callerName || "", redZone: msg.redZone, poi: msg.poi || "" }, client.id);
  } else if (t === "redzone_call") {
  } else if (t === "team_ping") {
  } else if (t === "boss_spawn" && r.hostId === client.id) {
    broadcastRoom(r, { type: "boss_spawn", team: msg.team || "ally", bossNum: msg.bossNum || 1 }, client.id);
  } else if (t === "boss_laser" && r.hostId === client.id) {
    broadcastRoom(r, { type: "boss_laser", from: msg.from, to: msg.to, team: msg.team || "ally" }, client.id);
    broadcastRoom(r, { type: "team_ping", team: msg.team || client.team || "ally", id: msg.id, x: msg.x, y: msg.y, z: msg.z, callerName: client.name, clear: !!msg.clear }, client.id);
    broadcastRoom(r, { type: "redzone_call", team: msg.team || client.team || "ally", x: msg.x, z: msg.z, playerId: client.id, playerName: client.name }, client.id);
    broadcastRoom(r, { type: "turret_shoot", from: msg.from, to: msg.to, team: msg.team }, client.id);
    broadcastRoom(r, { type: "tank_drive", tankId: msg.tankId, playerId: client.id, playerName: client.name, team: msg.team || client.team || "ally", baseTeam: msg.baseTeam || client.team || "ally", spotIdx: msg.spotIdx, mechType: msg.mechType || "optimus", x: msg.x, y: msg.y, z: msg.z, yaw: msg.yaw, turretYaw: msg.turretYaw, lean: msg.lean || 0, walkPhase: msg.walkPhase || 0, aimPitch: msg.aimPitch || 0, hp: msg.hp, maxHp: msg.maxHp, moving: !!msg.moving }, client.id);
    broadcastRoom(r, { type: "airdrop_open", dropId: msg.dropId, playerId: client.id, playerName: client.name });
    broadcastRoom(r, { type: "prop_destroy", propId: msg.propId }, client.id);
  } else if (t === "wave_revive") {
    broadcastRoom(r, { type: "wave_revive" });
  } else if (t === "game_over") {
    r.status = "ended";
    if (r.beaconIv) { clearInterval(r.beaconIv); r.beaconIv = null; }
    broadcastRoom(r, { type: "game_over", victory: msg.victory, winnerTeam: msg.winnerTeam || null, reason: msg.reason, partsCollected: msg.partsCollected !== undefined ? msg.partsCollected : r.partsCollected, wave: msg.wave, players: msg.players });
  }
}

// --- HTTP Static Server (safe whitelist: index.html, css/, js/) ---
const server = http.createServer((req, res) => {
  let reqPath = (req.url || "/").split("?")[0];
  if (reqPath === "/favicon.ico") {
    res.writeHead(204); res.end(); return;
  }
  if (reqPath === "/api/rooms") {
    res.writeHead(200, {
      "Content-Type": "application/json; charset=utf-8",
      "Access-Control-Allow-Origin": "*",
      "Cache-Control": "no-cache"
    });
    res.end(JSON.stringify({
      ok: true,
      app: "SMR_ISLAND_ESCAPE",
      serverId: SERVER_ID,
      port: PORT,
      lanUrls: getLanUrls(),
      rooms: getAllLanRooms()
    }));
    return;
  }
  if (reqPath === "/") reqPath = "/index.html";
  if (!/^\/(index\.html|css\/[\w.-]+|js\/[\w.-]+)$/.test(reqPath)) {
    res.writeHead(404); res.end("Not Found"); return;
  }
  const full = path.join(ROOT, reqPath.slice(1));
  fs.readFile(full, (err, data) => {
    if (err) { res.writeHead(404); res.end("Not Found"); return; }
    const ext = path.extname(full);
    res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream", "Cache-Control": "no-cache" });
    res.end(data);
  });
});

// --- WebSocket Upgrade Handler ---
server.on("upgrade", (req, socket) => {
  const key = req.headers["sec-websocket-key"];
  if (!key) { socket.destroy(); return; }
  const accept = crypto.createHash("sha1").update(key + WS_GUID).digest("base64");
  socket.write(
    "HTTP/1.1 101 Switching Protocols\r\n" +
    "Upgrade: websocket\r\n" +
    "Connection: Upgrade\r\n" +
    `Sec-WebSocket-Accept: ${accept}\r\n\r\n`
  );

  const client = { id: "P" + (nextClientId++), socket, roomCode: null, name: "Survivor", color: "#dc2626" };
  clients.set(client.id, client);
  send(client, { type: "welcome", id: client.id, lanUrls: getLanUrls() });

  let buf = Buffer.alloc(0);
  socket.on("data", (chunk) => {
    buf = Buffer.concat([buf, chunk]);
    while (buf.length >= 2) {
      const b0 = buf[0], b1 = buf[1];
      const opcode = b0 & 0x0f;
      const masked = (b1 & 0x80) !== 0;
      let len = b1 & 0x7f;
      let off = 2;
      if (len === 126) {
        if (buf.length < 4) return;
        len = buf.readUInt16BE(2); off = 4;
      } else if (len === 127) {
        if (buf.length < 10) return;
        len = Number(buf.readBigUInt64BE(2)); off = 10;
      }
      if (len > 2 * 1024 * 1024) { socket.destroy(); return; }
      const maskLen = masked ? 4 : 0;
      if (buf.length < off + maskLen + len) return;
      const mask = masked ? buf.subarray(off, off + 4) : null;
      const payload = Buffer.from(buf.subarray(off + maskLen, off + maskLen + len));
      buf = buf.subarray(off + maskLen + len);
      if (masked) {
        for (let i = 0; i < payload.length; i++) payload[i] ^= mask[i & 3];
      }
      if (opcode === 8) { socket.end(); return; }
      if (opcode === 9) { // ping -> pong
        const plen = Math.min(125, payload.length);
        const pong = Buffer.concat([Buffer.from([0x8a, plen]), payload.subarray(0, plen)]);
        try { socket.write(pong); } catch (_) {}
        continue;
      }
      if (opcode === 1) {
        try {
          const msg = JSON.parse(payload.toString("utf8"));
          handleMessage(client, msg);
        } catch (_) {}
      }
    }
  });

  const cleanup = () => {
    if (!clients.has(client.id)) return;
    leaveRoom(client);
    clients.delete(client.id);
  };
  socket.on("close", cleanup);
  socket.on("error", cleanup);
});

const CANDIDATE_PORTS = [PORT].concat([8080, 8081, 8082, 8088, 3000, 8888, 9090].filter((p) => p !== PORT));
let portTryIdx = 0;

function openBrowserUrl(url) {
  try {
    if (process.platform === "win32") exec(`start "" "${url}"`);
    else if (process.platform === "darwin") exec(`open "${url}"`);
    else exec(`xdg-open "${url}"`);
  } catch (_) {}
}

server.on("error", (err) => {
  if ((err.code === "EADDRINUSE" || err.code === "EACCES") && portTryIdx + 1 < CANDIDATE_PORTS.length) {
    console.log(`[!] Port ${PORT} unavailable (${err.code}), trying next port...`);
    portTryIdx++;
    PORT = CANDIDATE_PORTS[portTryIdx];
    server.listen(PORT, "0.0.0.0");
  } else {
    console.error("[ERROR] Failed to start LAN server:", err.message || err);
    process.exit(1);
  }
});

server.on("listening", () => {
  console.log("==================================================");
  console.log("  SMR-404: ISLAND BOAT ESCAPE - LAN SERVER READY");
  console.log("==================================================");
  console.log(`  This PC:       http://localhost:${PORT}`);
  for (const u of getLanUrls()) {
    console.log(`  Friends (LAN): ${u}`);
  }
  console.log("  Keep this window open while playing. Press Ctrl+C to stop.");
  console.log("==================================================");
  if (AUTO_OPEN) openBrowserUrl(`http://localhost:${PORT}`);
});

server.listen(PORT, "0.0.0.0");


// --- UDP LAN Broadcast Discovery (Auto-Find Other Servers on Same Wi-Fi/LAN) ---
let udpSock = null;
function sendUdpBeacon(targetIp) {
  if (!udpSock) return;
  const myUrls = getLanUrls();
  const payload = Buffer.from(JSON.stringify({
    app: "SMR_ISLAND_ESCAPE",
    kind: "beacon",
    serverId: SERVER_ID,
    port: PORT,
    url: myUrls[0] || `http://localhost:${PORT}`,
    rooms: Array.from(rooms.values()).map(roomPublic)
  }));
  try { udpSock.send(payload, 0, payload.length, UDP_PORT, targetIp || "255.255.255.255"); } catch (_) {}
}
function sendUdpDiscover() {
  if (!udpSock) return;
  const payload = Buffer.from(JSON.stringify({ app: "SMR_ISLAND_ESCAPE", kind: "discover", serverId: SERVER_ID }));
  try { udpSock.send(payload, 0, payload.length, UDP_PORT, "255.255.255.255"); } catch (_) {}
  sendUdpBeacon("255.255.255.255");
}
try {
  udpSock = dgram.createSocket({ type: "udp4", reuseAddr: true });
  udpSock.on("error", () => {});
  udpSock.on("message", (buf, rinfo) => {
    try {
      const m = JSON.parse(buf.toString("utf8"));
      if (m.app !== "SMR_ISLAND_ESCAPE" || m.serverId === SERVER_ID) return;
      if (m.kind === "discover") {
        sendUdpBeacon(rinfo.address);
      } else if (m.kind === "beacon") {
        const url = `http://${rinfo.address}:${m.port || 8080}`;
        lanPeers.set(m.serverId, { serverId: m.serverId, url, rooms: Array.isArray(m.rooms) ? m.rooms : [], updatedAt: Date.now() });
        broadcastRoomsList();
      }
    } catch (_) {}
  });
  udpSock.bind(UDP_PORT, () => {
    try { udpSock.setBroadcast(true); } catch (_) {}
    sendUdpDiscover();
    setInterval(() => sendUdpBeacon("255.255.255.255"), 3500);
  });
} catch (_) {}
