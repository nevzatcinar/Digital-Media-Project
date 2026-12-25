from app.models import TaskRecord


def test_task_record_accepts_cancelled_status():
    task = TaskRecord(
        id="cancelled-task",
        title="Cancelled task",
        description="A task that was cancelled before completion.",
        status="cancelled",
        created_at="created",
        updated_at="updated",
    )

    assert task.status == "cancelled"
