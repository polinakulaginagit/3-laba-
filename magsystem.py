import socket
import json
import math
import time
import random
from typing import Optional, Dict, Any, List

HOST = "127.0.0.1"
PORT = 8080
TEAM = "red"  #"blue"
STATE_INGAME = "InGame"

BASE_RADIUS = 2.0
PICKUP_RADIUS = 1.5
STEAL_RADIUS = 1.25
STEAL_CHASE_DIST = 7.0
STEAL_CHARGE_THRESH = 55.0
OPPORTUNISTIC_STEAL_DIST = 2.0
COMMAND_INTERVAL = 0.07

FIXED_STEALER_COUNT = 5
FIXED_HOME_COUNT = 10

ROLE_STEALER = "stealer"
ROLE_HOME = "home"
ROLE_CENTER = "center"

MAP_X_MIN, MAP_X_MAX = -145, 145
MAP_Z_MIN, MAP_Z_MAX = -150, 150
CENTER_Z_MIN, CENTER_Z_MAX = -42, 42


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def distance(p1, p2):
    return math.hypot(p1["x"] - p2["x"], p1["z"] - p2["z"])


def send(sock, obj):
    sock.sendall((json.dumps(obj) + "\n").encode())


def get_team_base(bases, team):
    for b in bases:
        if str(b.get("team")).lower() == team.lower():
            return b
    return None


def get_enemy_base(bases, team):
    for b in bases:
        if str(b.get("team")).lower() != team.lower():
            return b
    return None


def team_sign(team: str) -> int:
    return -1 if team.lower() == "blue" else 1


def is_my_half(z: float, team: str) -> bool:
    return z * team_sign(team) > 0


def is_enemy_half(z: float, team: str) -> bool:
    return z * team_sign(team) < 0


def is_center(z: float) -> bool:
    return CENTER_Z_MIN <= z <= CENTER_Z_MAX


def pos(x, y, z):
    return {"x": clamp(x, MAP_X_MIN, MAP_X_MAX), "y": y, "z": clamp(z, MAP_Z_MIN, MAP_Z_MAX)}


class SmartAgent:
    def __init__(self, agent_id, role):
        self.id = str(agent_id)
        self.role = role
        self.last_cmd_time = 0.0
        self.last_pos = None
        self.stuck_ticks = 0
        self.patrol_target = None
        self.no_treasure_ticks = 0

    def can_send(self):
        now = time.time()
        if now - self.last_cmd_time < COMMAND_INTERVAL:
            return False
        self.last_cmd_time = now
        return True

    def make_cmd(self, action, target=None):
        if not self.can_send():
            return None
        cmd = {"Id": self.id, "action": action}
        if target is not None:
            cmd["target"] = target
        return cmd

    def update_stuck_state(self, current_pos):
        if self.last_pos is None:
            self.last_pos = dict(current_pos)
            self.stuck_ticks = 0
            return
        moved = distance(current_pos, self.last_pos)
        self.stuck_ticks = self.stuck_ticks + 1 if moved < 0.04 else 0
        self.last_pos = dict(current_pos)

    def jitter_point(self, current_pos, power=18):
        angle = random.uniform(0, math.tau)
        return pos(
            current_pos["x"] + math.cos(angle) * power,
            current_pos.get("y", 0),
            current_pos["z"] + math.sin(angle) * power,
        )

    def leave_base_point(self, team, my_base):
        y = my_base["pos"].get("y", 0)
        sign = team_sign(team)
        if self.role == ROLE_HOME:
            return pos(random.uniform(-110, 110), y, sign * random.uniform(45, 125))
        if self.role == ROLE_CENTER:
            return pos(random.uniform(-135, 135), y, random.uniform(-35, 35))
        return pos(random.uniform(-135, 135), y, -sign * random.uniform(20, 120))

    def patrol_point(self, team, my_base, enemy_base=None):
        y = my_base["pos"].get("y", 0)
        sign = team_sign(team)

        if self.role == ROLE_HOME:
            if self.no_treasure_ticks < 35:
                x = random.choice([-1, 1]) * random.uniform(35, 115)
                z = sign * random.uniform(45, 130)
            else:
                x = random.choice([-1, 1]) * random.uniform(105, 145)
                z = sign * random.uniform(15, 145)
            return pos(x, y, z)

        if self.role == ROLE_CENTER:
            if self.no_treasure_ticks < 25:
                return pos(random.uniform(-140, 140), y, random.uniform(-38, 38))
            return pos(random.uniform(-140, 140), y, -sign * random.uniform(25, 145))

        if enemy_base and random.random() < 0.55:
            ez = enemy_base["pos"]["z"]
            return pos(random.uniform(-130, 130), y, ez + random.uniform(-35, 35))
        return pos(random.uniform(-145, 145), y, -sign * random.uniform(25, 145))

    def free_treasures(self, treasures, reserved):
        result = []
        for t in treasures:
            if t.get("isPicked") or t.get("holderAgentId") is not None:
                continue
            tid = str(t.get("id"))
            if tid in reserved and reserved[tid] != self.id:
                continue
            result.append(t)
        return result

    def golem_penalty(self, tpos, golems):
        penalty = 1.0
        for g in golems:
            d = distance(tpos, g["pos"])
            if d < 4.0:
                penalty *= 0.25
            elif d < 8.0:
                penalty *= 0.55
        return penalty

    def choose_best_treasure(self, current_pos, treasures, my_base, golems, team, reserved):
        free = self.free_treasures(treasures, reserved)
        if not free:
            return None

        best = None
        best_score = -10**9

        for t in free:
            tpos = t["pos"]
            z = tpos["z"]
            value = t.get("value", 0) or 10
            weight = t.get("weight", 0) or 0
            d_agent = distance(current_pos, tpos)
            d_base = distance(tpos, my_base["pos"])

            score = (value * 3.0 + weight * 0.7) / (d_agent + 12.0)
            score += value / (d_base + 30.0)
            score *= self.golem_penalty(tpos, golems)

            if self.role == ROLE_HOME:
                if not is_my_half(z, team):
                    continue
                if abs(z) > 70:
                    score *= 1.35
                if abs(tpos["x"]) > 95:
                    score *= 1.25

            elif self.role == ROLE_CENTER:
                center_exists = any(is_center(ft["pos"]["z"]) for ft in free)
                if center_exists:
                    if not is_center(z):
                        continue
                    score *= 1.8
                else:
                    if is_center(z):
                        score *= 1.8
                    elif is_my_half(z, team):
                        score *= 0.5  
                    elif is_enemy_half(z, team):
                        score *= 1.0  
                    else:
                        continue

            elif self.role == ROLE_STEALER:
                if weight >= 30:
                    score *= 1.6
                if value >= 100:
                    score *= 1.5
                if is_enemy_half(z, team):
                    score *= 1.25

            score *= random.uniform(0.96, 1.04)
            if score > best_score:
                best_score = score
                best = t

        return best

    def valuable_enemy_carriers(self, current_pos, enemies):
        targets = []
        for e in enemies:
            if not e.get("hasTreasure") or e.get("isStunned"):
                continue
            epos = e.get("pos")
            if not epos:
                continue
            weight = e.get("weight", 0) or 0
            value = e.get("value", 0) or 0
            priority = value * 2 + weight
            if weight >= 30 or value >= 100 or priority == 0:
                targets.append((e, priority, distance(current_pos, epos)))
        return targets

    def try_role_steal(self, current_pos, enemies, steal_ready, steal_charge):
        targets = self.valuable_enemy_carriers(current_pos, enemies)
        if not targets:
            return None

        enemy, priority, d = min(targets, key=lambda item: item[2] - min(item[1] / 80.0, 5.0))

        if steal_ready and d <= STEAL_RADIUS:
            return self.make_cmd("steal")

        if self.role == ROLE_STEALER:
            if (steal_ready or steal_charge >= STEAL_CHARGE_THRESH) and d <= STEAL_CHASE_DIST:
                return self.make_cmd("position", enemy["pos"])

        return None

    def try_opportunistic_steal(self, current_pos, enemies, steal_ready):
        if not steal_ready:
            return None
        targets = self.valuable_enemy_carriers(current_pos, enemies)
        if not targets:
            return None
        enemy, _, d = min(targets, key=lambda item: item[2])
        if d <= OPPORTUNISTIC_STEAL_DIST:
            return self.make_cmd("steal")
        return None

    def evade_golem(self, current_pos, golems):
        for g in golems:
            gpos = g.get("pos")
            if not gpos:
                continue
            targeted = str(g.get("targetAgentId")) == self.id
            too_close = distance(current_pos, gpos) < 1.7
            if not targeted and not too_close:
                continue

            dx = current_pos["x"] - gpos["x"]
            dz = current_pos["z"] - gpos["z"]
            length = math.hypot(dx, dz)
            if length < 0.1:
                dx, dz = random.choice([-1, 1]), random.choice([-1, 1])
                length = math.hypot(dx, dz)
            dx, dz = dx / length, dz / length
            power = 26 if targeted else 15
            return self.make_cmd("position", pos(
                current_pos["x"] + dx * power,
                current_pos.get("y", 0),
                current_pos["z"] + dz * power,
            ))
        return None

    def decide(self, agent, world, team, reserved, my_agents):
        if world.get("gameState") != STATE_INGAME or agent.get("isStunned"):
            return None

        current_pos = agent.get("pos")
        if not current_pos:
            return None

        my_base = get_team_base(world.get("bases", []), team)
        if not my_base:
            return None
        enemy_base = get_enemy_base(world.get("bases", []), team)

        self.update_stuck_state(current_pos)

        if agent.get("hasTreasure"):
            self.no_treasure_ticks = 0
            self.patrol_target = None
            if distance(current_pos, my_base["pos"]) <= BASE_RADIUS:
                return self.make_cmd("drop")
            return self.make_cmd("position", my_base["pos"])

        evade = self.evade_golem(current_pos, world.get("golems", []))
        if evade:
            return evade

        if self.stuck_ticks > 22:
            self.stuck_ticks = 0
            self.patrol_target = None
            return self.make_cmd("position", self.jitter_point(current_pos, power=22))

        if distance(current_pos, my_base["pos"]) < 3.2:
            self.patrol_target = None
            return self.make_cmd("position", self.leave_base_point(team, my_base))

        enemies = [a for a in world.get("agents", []) if str(a.get("team")).lower() != team.lower()]
        steal_ready = agent.get("stealAbilityReady", False)
        steal_charge = agent.get("stealChargePercentage", 0) or 0

        if self.role == ROLE_STEALER:
            steal_cmd = self.try_role_steal(current_pos, enemies, steal_ready, steal_charge)
            if steal_cmd:
                return steal_cmd

        treasures = world.get("treasures", [])
        golems = world.get("golems", [])
        best = self.choose_best_treasure(current_pos, treasures, my_base, golems, team, reserved)
        if best:
            self.no_treasure_ticks = 0
            self.patrol_target = None
            reserved[str(best["id"])] = self.id
            if distance(current_pos, best["pos"]) <= PICKUP_RADIUS:
                return self.make_cmd("pickup", best["pos"])
            return self.make_cmd("position", best["pos"])

        self.no_treasure_ticks += 1

        opportunistic = self.try_opportunistic_steal(current_pos, enemies, steal_ready)
        if opportunistic:
            return opportunistic

        if self.patrol_target is None or distance(current_pos, self.patrol_target) < 4.0:
            self.patrol_target = self.patrol_point(team, my_base, enemy_base)
        return self.make_cmd("position", self.patrol_target)


def assign_roles(my_agents):
    total = len(my_agents)
    stealers_cnt = min(FIXED_STEALER_COUNT, max(2, total // 6))
    home_cnt = min(FIXED_HOME_COUNT, max(4, total // 4))

    if stealers_cnt + home_cnt > total:
        stealers_cnt = max(1, total // 5)
        home_cnt = max(1, total // 5)

    roles = [ROLE_STEALER] * stealers_cnt + [ROLE_HOME] * home_cnt
    while len(roles) < total:
        roles.append(ROLE_CENTER)

    sorted_agents = sorted(my_agents, key=lambda a: str(a.get("agentId")))
    random.shuffle(roles)
    return {str(a.get("agentId")): roles[i] for i, a in enumerate(sorted_agents)}


def start_client(team_name):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(None)

    agents: Dict[str, SmartAgent] = {}
    assigned_roles: Dict[str, str] = {}

    try:
        sock.connect((HOST, PORT))
        print(f"[{team_name.upper()}] Подключение")
        send(sock, {"team": team_name})

        buffer = ""
        player_id = None

        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buffer += chunk.decode("utf-8", errors="ignore")

            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                if not line.strip():
                    continue

                try:
                    msg = json.loads(line)
                except Exception:
                    continue

                if msg.get("type") == "joinAccepted":
                    player_id = msg.get("playerId")
                    print("Принят. Ready")
                    send(sock, {"actions": [{"action": "ready"}]})
                    continue

                if msg.get("type") == "joinRejected":
                    print(f"Отказ: {msg.get('reason')}")
                    return

                if msg.get("type") == "gameEvent":
                    ev = msg.get("eventType")
                    if ev == "start":
                        print("Игра началась")
                    elif ev == "result":
                        print(f"Результат: {msg}")
                    continue

                if not player_id or "agents" not in msg:
                    continue

                all_agents = msg["agents"]
                my_agents = [a for a in all_agents if str(a.get("team")).lower() == team_name.lower()]
                if not my_agents:
                    continue

                if not assigned_roles or len(assigned_roles) != len(my_agents):
                    assigned_roles = assign_roles(my_agents)
                    print("Роли назначены:")
                    for aid, role in assigned_roles.items():
                        print(f"  агент {aid}: {role}")

                for a in my_agents:
                    aid = str(a.get("agentId"))
                    if aid not in agents:
                        agents[aid] = SmartAgent(aid, assigned_roles.get(aid, ROLE_CENTER))
                    else:
                        agents[aid].role = assigned_roles.get(aid, agents[aid].role)

                reserved_this_tick: Dict[str, str] = {}

                role_priority = {ROLE_STEALER: 1, ROLE_HOME: 2, ROLE_CENTER: 3}
                my_agents_sorted = sorted(
                    my_agents,
                    key=lambda a: (
                        0 if a.get("hasTreasure") else role_priority.get(assigned_roles.get(str(a.get("agentId")), ROLE_CENTER), 9),
                        str(a.get("agentId")),
                    ),
                )

                actions = []
                for a in my_agents_sorted:
                    aid = str(a.get("agentId"))
                    bot = agents.get(aid)
                    if not bot:
                        continue
                    cmd = bot.decide(a, msg, team_name, reserved_this_tick, my_agents_sorted)
                    if cmd:
                        actions.append(cmd)

                if actions:
                    send(sock, {"actions": actions})

    except Exception as e:
        print("Ошибка:", e)
    finally:
        sock.close()
        print("Отключён.")


if __name__ == "__main__":
    import sys
    team = sys.argv[1] if len(sys.argv) > 1 else TEAM
    start_client(team)
