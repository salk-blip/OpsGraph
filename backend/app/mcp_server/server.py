from mcp.server.fastmcp import FastMCP

from app.mcp_server.client import MCPClient


def create_server(client: MCPClient | None = None) -> FastMCP:
    client = client or MCPClient()
    server = FastMCP("OpsGraph")
    for tool in (client.query_prometheus, client.query_otel_traces,
                 client.fetch_container_logs, client.inspect_mysql_readonly,
                 client.get_git_recent_diff):
        server.tool()(tool)
    return server


if __name__ == "__main__":
    create_server().run()
