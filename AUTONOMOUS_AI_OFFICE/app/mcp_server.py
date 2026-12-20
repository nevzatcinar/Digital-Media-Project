from mcp.server import MCPServer

from app.config import settings
from app.orchestrator import orchestrator


mcp = MCPServer(
    name="Autonomous AI Office",
    version="0.1.0",
    instructions=(
        "Autonomous AI Office görev yönetim sunucusu. "
        "Kullanıcı adına görev oluşturabilir, görevleri listeleyebilir "
        "ve görev sonuçlarını inceleyebilirsin."
    ),
)


@mcp.tool()
def office_status() -> dict:
    """AI Office sisteminin durumunu ve çalışma modunu gösterir."""
    return {
        "status": "online",
        "app": settings.app_name,
        "demo_mode": settings.demo_mode,
        "available_agents": [
            "CEO",
            "CTO",
            "RESEARCH",
            "CREATIVE",
            "AUDITOR",
        ],
    }


@mcp.tool()
def create_task(title: str, description: str) -> dict:
    """AI Office'e yeni görev gönderir ve çalıştırır."""
    if not title.strip():
        return {"error": "Görev başlığı boş olamaz."}

    if not description.strip():
        return {"error": "Görev açıklaması boş olamaz."}

    task_id = orchestrator.create_task(title, description)
    orchestrator.run_task(task_id)

    return {
        "task_id": task_id,
        "status": "completed_or_review",
        "message": "Görev çalıştırıldı. Sonucu get_task ile kontrol edebilirsin.",
    }


@mcp.tool()
def list_tasks() -> list:
    """AI Office üzerindeki görevlerin listesini getirir."""
    return orchestrator.list_tasks()


@mcp.tool()
def get_task(task_id: str) -> dict:
    """Belirtilen görevin sonucunu ve işlem geçmişini getirir."""
    result = orchestrator.get_task(task_id)

    if result is None:
        return {"error": "Görev bulunamadı."}

    return result


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="127.0.0.1",
        port=8001,
    )