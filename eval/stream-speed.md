# Streamed vs plain speed (2026-12-01T19:22+00:00)

Route `nvidia/mistral-large-4`, prompt about 17,309 tokens of code plus the B0/B1 system prompt, max_tokens 1000, temperature 0, calls alternating.

| # | Mode | OK | Latency s | Completion | Reasoning | Tokens/s | Finish | Error |
|---|---|---|---|---|---|---|---|---|
| 1 | plain | yes | 18 | 117 | 116 | 6.6 | stop |  |
| 2 | streamed | no | 0 | 0 | 0 |  |  | empty_output (HTTP None): response had no content (finish_reason=length, completion_tokens=1000, reasoning_tokens=999) |
| 3 | plain | yes | 4 | 106 | 105 | 30.0 | stop |  |
| 4 | streamed | yes | 12 | 93 | 92 | 7.7 | stop |  |
| 5 | plain | yes | 14 | 106 | 105 | 7.8 | stop |  |
| 6 | streamed | yes | 3 | 106 | 105 | 31.1 | stop |  |

| Mode | Calls ok | Median tokens/s |
|---|---|---|
| plain | 3 of 3 | 7.8 |
| streamed | 2 of 3 | 19.4 |
