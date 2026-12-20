"""Build a small fake Player.log that exercises the parts of the format we rely on."""
import json

ME, OPP = 1, 2
MATCH = "match-0001"


def hdr(label, src="Match", dst="ME"):
    return f"[UnityCrossThreadLogger]1/2/2027 7:00:00 PM: {src} to {dst}: {label}"


def gre(*msgs, ts=1800000000000):
    return json.dumps({"transactionId": "t", "timestamp": str(ts),
                       "greToClientEvent": {"greToClientMessages": list(msgs)}})


def gsm(state_id, body, kind="GameStateType_Diff"):
    return {"type": "GREMessageType_GameStateMessage", "systemSeatIds": [ME], "gameStateId": state_id,
            "gameStateMessage": {"type": kind, "gameStateId": state_id, **body}}


def zone(zid, ztype, owner, ids, vis="Visibility_Public"):
    z = {"zoneId": zid, "type": f"ZoneType_{ztype}", "visibility": vis, "objectInstanceIds": ids}
    if owner:
        z["ownerSeatId"] = owner
    return z


def card(iid, grp, zid, owner, types=("Land",), vis="Visibility_Public", **kw):
    o = {"instanceId": iid, "grpId": grp, "type": "GameObjectType_Card", "zoneId": zid,
         "visibility": vis, "ownerSeatId": owner, "controllerSeatId": owner,
         "cardTypes": [f"CardType_{t}" for t in types]}
    o.update(kw)
    return o


def ann(aid, atype, affected, affector=None, **details):
    d = []
    for k, v in details.items():
        if isinstance(v, str):
            d.append({"key": k, "type": "KeyValuePairValueType_string", "valueString": [v]})
        else:
            d.append({"key": k, "type": "KeyValuePairValueType_int32", "valueInt32": [v]})
    a = {"id": aid, "type": [f"AnnotationType_{atype}"], "affectedIds": affected, "details": d}
    if affector:
        a["affectorId"] = affector
    return a


ROOM = {"transactionId": "r", "timestamp": "1800000000000", "matchGameRoomStateChangedEvent": {"gameRoomInfo": {
    "gameRoomConfig": {"matchId": MATCH, "reservedPlayers": [
        {"userId": "U1", "playerName": "Me", "systemSeatId": 1, "teamId": 1, "eventId": "Play"},
        {"userId": "U2", "playerName": "Villain", "systemSeatId": 2, "teamId": 2, "eventId": "Play"}]},
    "stateType": "MatchGameRoomStateType_Playing"}}}

FINAL = {"transactionId": "f", "matchGameRoomStateChangedEvent": {"gameRoomInfo": {
    "gameRoomConfig": {"matchId": MATCH, "reservedPlayers": []},
    "stateType": "MatchGameRoomStateType_MatchCompleted",
    "finalMatchResult": {"matchId": MATCH, "resultList": [
        {"scope": "MatchScope_Game", "result": "ResultType_WinLoss", "winningTeamId": 1, "reason": "ResultReason_Game"},
        {"scope": "MatchScope_Match", "result": "ResultType_WinLoss", "winningTeamId": 1, "reason": "ResultReason_Game"}]}}}}

ZONES = lambda my_hand, my_bf, opp_bf, opp_gy=(), opp_hand=(301, 302, 303): [
    zone(28, "Battlefield", 0, list(my_bf) + list(opp_bf)),
    zone(27, "Stack", 0, []),
    zone(31, "Hand", ME, list(my_hand), "Visibility_Private"),
    zone(32, "Library", ME, list(range(400, 450)), "Visibility_Hidden"),
    zone(33, "Graveyard", ME, []),
    zone(35, "Hand", OPP, list(opp_hand), "Visibility_Private"),
    zone(36, "Library", OPP, list(range(500, 550)), "Visibility_Hidden"),
    zone(37, "Graveyard", OPP, list(opp_gy)),
]

GAME_INFO = {"matchID": MATCH, "gameNumber": 1, "stage": "GameStage_Play"}
PLAYERS = [{"systemSeatNumber": 1, "teamId": 1, "lifeTotal": 20, "startingLifeTotal": 20},
           {"systemSeatNumber": 2, "teamId": 2, "lifeTotal": 20, "startingLifeTotal": 20}]

CLIENT_MULLIGAN = """{
  "requestId": 9,
  "clientToMatchServiceMessageType": "ClientToMatchServiceMessageType_ClientToGREMessage",
  "payload": {
    "type": "ClientMessageType_MulliganResp",
    "mulliganResp": {
      "decision": "MulliganOption_Mulligan"
    }
  }
}"""


def build() -> list[str]:
    L = ["Mono path[0] = 'C:/Arena/MTGA_Data/Managed'", "DETAILED LOGS: ENABLED",
         "Startup Timestamp: 1/2/2027 6:59:00 PM", "some unity noise"]
    L += [hdr("MatchGameRoomStateChangedEvent"), json.dumps(ROOM)]
    L += [hdr("GreToClientEvent"), gre({"type": "GREMessageType_ConnectResp", "systemSeatIds": [ME],
                                        "connectResp": {"deckMessage": {"deckCards": [1001] * 4 + [2001] * 20}}})]
    # Full state: my hand 101,102 (Forest, Bear); opponent nothing shown yet.
    L += [hdr("GreToClientEvent"), gre(gsm(1, {
        "gameInfo": GAME_INFO, "players": PLAYERS,
        "turnInfo": {"turnNumber": 1, "activePlayer": 2, "phase": "Phase_Main1"},
        "zones": ZONES([101, 102], [], []),
        "gameObjects": [card(101, 2001, 31, ME, vis="Visibility_Private"),
                        card(102, 1001, 31, ME, ("Creature",), "Visibility_Private",
                             power={"value": 2}, toughness={"value": 2})],
    }, "GameStateType_Full"))]
    L += [hdr("ClientToGremessage", "ME", "Match"), *CLIENT_MULLIGAN.splitlines()]
    # Opponent plays a land (hand id 301 becomes 310 on battlefield).
    L += [hdr("GreToClientEvent"), gre(gsm(2, {
        "zones": ZONES([101, 102], [], [310], opp_hand=[302, 303]),
        "gameObjects": [card(310, 3001, 28, OPP)],
        "diffDeletedInstanceIds": [301],
        "annotations": [ann(1, "ObjectIdChanged", [301], orig_id=301, new_id=310),
                        ann(2, "ZoneTransfer", [310], zone_src=35, zone_dest=28, category="PlayLand")],
    }))]
    # My turn 2: play Forest, cast Bear; opponent's land deals... nothing; I lose 3 life to a burn spell later.
    L += [hdr("GreToClientEvent"), gre(gsm(3, {
        "turnInfo": {"turnNumber": 2, "activePlayer": 1, "phase": "Phase_Main1"},
        "zones": ZONES([], [111, 112], [310], opp_hand=[302, 303]),
        "gameObjects": [card(111, 2001, 28, ME), card(112, 1001, 28, ME, ("Creature",),
                                                       power={"value": 2}, toughness={"value": 2}, isTapped=True)],
        "annotations": [ann(3, "NewTurnStarted", [1], 1),
                        ann(4, "ObjectIdChanged", [101], orig_id=101, new_id=111),
                        ann(5, "ZoneTransfer", [111], zone_src=31, zone_dest=28, category="PlayLand"),
                        ann(6, "ObjectIdChanged", [102], orig_id=102, new_id=112),
                        ann(7, "ZoneTransfer", [112], zone_src=31, zone_dest=28, category="CastSpell")],
    }))]
    # Opponent turn 3: casts Shock (302 -> 320) at me, it resolves to graveyard (320 -> 321).
    L += [hdr("GreToClientEvent"), gre(gsm(4, {
        "turnInfo": {"turnNumber": 3, "activePlayer": 2, "phase": "Phase_Main1"},
        "players": [{"systemSeatNumber": 1, "teamId": 1, "lifeTotal": 18}],
        "zones": ZONES([], [111, 112], [310], opp_gy=[321], opp_hand=[303]),
        "gameObjects": [card(321, 3002, 37, OPP, ("Instant",))],
        "diffDeletedInstanceIds": [302],
        "annotations": [ann(8, "ObjectIdChanged", [302], orig_id=302, new_id=320),
                        ann(9, "ZoneTransfer", [320], zone_src=35, zone_dest=27, category="CastSpell"),
                        ann(10, "ModifiedLife", [1], 320, life=-2),
                        ann(11, "ObjectIdChanged", [320], orig_id=320, new_id=321),
                        ann(12, "ZoneTransfer", [321], zone_src=27, zone_dest=37, category="Resolve")],
    }))]
    # Re-sent (queued) copy of state 4 must not double-count.
    L += [hdr("GreToClientEvent"), gre({**gsm(4, {"annotations": [ann(10, "ModifiedLife", [1], 320, life=-2)]}),
                                        "type": "GREMessageType_QueuedGameStateMessage"})]
    # Game over.
    L += [hdr("GreToClientEvent"), gre(gsm(5, {
        "gameInfo": {**GAME_INFO, "stage": "GameStage_GameOver",
                     "results": [{"scope": "MatchScope_Game", "result": "ResultType_WinLoss",
                                  "winningTeamId": 1, "reason": "ResultReason_Concede"}]},
        "players": [{"systemSeatNumber": 2, "teamId": 2, "lifeTotal": 0}],
    }))]
    L += [hdr("MatchGameRoomStateChangedEvent"), json.dumps(FINAL)]
    return [l + "\n" for l in L]
