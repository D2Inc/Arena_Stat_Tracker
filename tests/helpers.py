"""Synthetic log helpers shared by tests."""
import json

from synthetic_log import build, gre, gsm, hdr, ME


def _actions(state_id, actions):
    return {"type": "GREMessageType_ActionsAvailableReq", "systemSeatIds": [ME], "msgId": 50,
            "gameStateId": state_id, "actionsAvailableReq": {"actions": actions}}


def _game_lines():
    """The synthetic game up to my turn 2, then Arena asks me to act."""
    lines = build()
    cut = next(i for i, l in enumerate(lines) if '"turnNumber": 3' in l) - 1   # before opp turn 3
    head = lines[:cut]
    head += [hdr("GreToClientEvent") + "\n", gre(_actions(3, [
        {"actionType": "ActionType_Cast", "grpId": 1001, "instanceId": 102},
        {"actionType": "ActionType_Activate_Mana", "grpId": 2001, "instanceId": 111},
        {"actionType": "ActionType_Pass"}])) + "\n"]
    return head
