Decide which tool the next step needs and call it. The tools, each with its description and the JSON schema of its arguments, are:

{candidates}

Write the call as one JSON object with the keys "tool" (the tool's name) and "args" (an object holding the arguments), in one ```json fenced block, and nothing else. Write one call only, like this:

```json
{"tool": "example_tool", "args": {"name": "value"}}
```
