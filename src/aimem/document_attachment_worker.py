"""Prepare or validate a cited analysis of one host-authorized attachment.

The host owns authentication and receipt validation. This worker never opens
an attachment path, calls a model, or writes a memory database.
"""
from __future__ import annotations

import argparse
import json
import sys

from .document_once import MAX_BYTES, extraction_request, parse_document, validate_points

MAX_RESULT_BYTES = 32768


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('label', help='Display file name, not a path')
    parser.add_argument('--validate-result', action='store_true',
                        help='Read one UTF-8 JSON result line before the exact attachment bytes')
    args = parser.parse_args()
    try:
        stream = sys.stdin.buffer
        result = None
        if args.validate_result:
            wire = stream.readline(MAX_RESULT_BYTES + 2)
            if not wire.endswith(b'\n') or len(wire) > MAX_RESULT_BYTES + 1:
                raise ValueError('Missing or oversized result frame')
            result = json.loads(wire.decode('utf-8'))
        document = parse_document(args.label, stream.read(MAX_BYTES + 1))
        output = ({'content_id': document.content_id, 'points': validate_points(document, result), 'saved': False}
                  if args.validate_result else extraction_request(document))
        payload = json.dumps(output, ensure_ascii=False).encode('utf-8')
        sys.stdout.buffer.write(payload + b'\n')
    except Exception:
        # Parser and model-response errors can contain document data.
        print('Selected attachment analysis could not be validated' if args.validate_result
              else 'Selected attachment could not be parsed', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
