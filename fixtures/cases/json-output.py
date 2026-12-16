"""Python 3.12. Only accept one JSON object in a known transport envelope."""
import json

def unique_object(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate key")
    return result

def parse(text):
    text = text.strip()
    lines = text.splitlines()
    if len(lines) >= 3 and lines[0] == "```json" and lines[-1] == "```":
        text = "\n".join(lines[1:-1])
    obj = json.loads(text, object_pairs_hook=unique_object)
    if (type(obj) is not dict or set(obj) != {"message", "count"}
            or type(obj["message"]) is not str or type(obj["count"]) is not int):
        raise ValueError("unexpected shape")
    return obj

goal = {"message": "A } B ```", "count": 0}
raw = json.dumps(goal)
for data in [raw, "```json\n" + raw + "\n```"]:
    assert parse(data) == goal
bad = [raw+raw, "Result: "+raw, '{"message":"x","count":true}',
       '{"message":"x","count":1,"count":2}', raw[:-1]]
for data in bad:
    try:
        parse(data)
    except ValueError:
        continue
    raise AssertionError(data)
print("2 accepted, 5 rejected")
