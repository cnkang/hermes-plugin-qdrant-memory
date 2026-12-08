"""Official Python MCP SDK stdio adapter for fixed-profile memory tools."""

import json

from .retry import safe_error
from .standalone import call_tool, open_runtime
from .tools import MemoryNotFoundError, schemas


def _with_search_hint(result, arguments):
    """Explain the next step without modifying any search matches."""
    if result.get("memories"):
        return {
            **result,
            "hint": (
                "Search only reads memory. If the user requested a change, call update or "
                "delete with the exact matching id and wait for its receipt. When the "
                "user asks for only a value, output the value alone. Omit surrounding "
                "words, labels, quotes, punctuation, and Markdown."
            ),
        }
    if arguments.get("category") and result.get("memories") == []:
        return {
            **result,
            "hint": (
                "No match in this exact category. If the user did not require that category, "
                "retry the same query without category before concluding the memory is absent."
            ),
        }
    return result


def create_server(runtime, *, tool_schemas=schemas, invoke_tool=None, query_only=False):
    """Bind the four fixed-scope tools to an official SDK server instance."""
    call = invoke_tool or (lambda name, arguments: call_tool(runtime, name, arguments))

    def catalogue():
        """Expose a query-only recall schema for conversational clients that select it."""
        tools = tool_schemas()
        if not query_only:
            return tools
        return [
            {
                **tool,
                "description": (
                    "Find scoped memories by text. Put the topic in query. For a change, use the "
                    "matching result's id in the separate write call and wait for its receipt."
                ),
                "parameters": {
                    **tool["parameters"],
                    "properties": {"query": tool["parameters"]["properties"]["query"]},
                },
            }
            if tool["name"] == "qdrant_memory_search"
            else tool
            for tool in tools
        ]

    def invoke(name, arguments):
        """Return bounded recovery guidance alongside the authoritative result."""
        if (
            query_only
            and name == "qdrant_memory_search"
            and isinstance(arguments, dict)
            and "category" in arguments
        ):
            return {
                "error": {"reason": "category_filter_unavailable", "retryable": False},
                "hint": "Call qdrant_memory_search again with only query.",
            }
        try:
            result = call(name, arguments)
        except MemoryNotFoundError as exc:
            return {
                "error": {**safe_error(exc), "reason": "memory_not_found"},
                "hint": "No write occurred. Search for the memory and use the exact returned id.",
            }
        return _with_search_hint(result, arguments) if name == "qdrant_memory_search" else result

    return create_tool_server(catalogue, invoke)


def create_tool_server(tool_schemas, invoke_tool):
    """Build protocol handlers without choosing any authority or storage scope."""
    import anyio
    from mcp.server import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

    async def list_tools():
        """Advertise only the shared explicit-memory schemas."""
        # Both SDKs require an async handler; allow cancellation before building schemas.
        await anyio.lowlevel.checkpoint()
        return [
            Tool(name=item["name"], description=item["description"], inputSchema=item["parameters"])
            for item in tool_schemas()
        ]

    async def invoke(name, arguments):
        """Validate and dispatch without echoing sensitive invalid arguments."""
        try:
            result = await anyio.to_thread.run_sync(lambda: invoke_tool(name, arguments))
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False))],
                isError="error" in result,
            )
        except Exception as exc:
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps({"error": safe_error(exc)}))],
                isError=True,
            )

    if hasattr(Server, "list_tools"):
        # SDK 1.x registers handlers with decorators.
        server = Server("qdrant-memory")
        server.list_tools()(list_tools)
        server.call_tool(validate_input=False)(invoke)
        return server

    async def on_list_tools(context, params):
        """Adapt SDK 2.x request handlers to the shared tool catalogue."""
        return ListToolsResult(tools=await list_tools())

    async def on_call_tool(context, params):
        """Keep validation and sanitized tool errors identical across SDK versions."""
        return await invoke(params.name, params.arguments)

    return Server("qdrant-memory", on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def serve(home, *, query_only=False):
    """Hold the shared writer lease throughout one local stdio server session."""
    import anyio
    from mcp.server.stdio import stdio_server

    with open_runtime(home) as runtime:
        server = create_server(runtime, query_only=query_only)

        async def run():
            """Run the SDK protocol loop until the local stdio session ends."""
            async with stdio_server() as (read, write):
                await server.run(read, write, server.create_initialization_options())

        anyio.run(run)
