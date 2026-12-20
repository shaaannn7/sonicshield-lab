import json
import marshal
import pickle


def bad_decode(blob: bytes, expr: str) -> object:
    # ruleid: sonicshield-unsafe-deserialization
    a = pickle.loads(blob)
    # ruleid: sonicshield-unsafe-deserialization
    b = marshal.loads(blob)
    # ruleid: sonicshield-unsafe-deserialization
    c = eval(expr)
    return a, b, c


def safe_decode(text: str) -> object:
    # ok: sonicshield-unsafe-deserialization
    return json.loads(text)
