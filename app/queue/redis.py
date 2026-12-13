import json
import time

from app.queue.base import Job

EXTRACT_QUEUE = "receipt:queue"
CLASSIFY_QUEUE = "receipt:classify"


class RedisQueue:
    def __init__(self, redis_client, queue_key: str = EXTRACT_QUEUE) -> None:
        self._redis = redis_client
        self._queue_key = queue_key

    def enqueue(self, job: Job) -> None:
        job.queue_entered_at = time.time()
        payload = json.dumps(
            {
                "job_id": job.job_id,
                "image_base64": job.image_base64,
                "mime_type": job.mime_type,
                "auto_categorize": job.auto_categorize,
                "categories": job.categories,
                "user_id": job.user_id,
                "enqueued_at": job.enqueued_at,
                "queue_entered_at": job.queue_entered_at,
            }
        )
        self._redis.lpush(self._queue_key, payload)

    def dequeue(self) -> Job | None:
        item = self._redis.brpop(self._queue_key, timeout=1)
        if item is None:
            return None
        data = json.loads(item[1])
        return Job(
            job_id=data["job_id"],
            image_base64=data["image_base64"],
            mime_type=data["mime_type"],
            auto_categorize=bool(data.get("auto_categorize", False)),
            categories=data.get("categories") or [],
            user_id=data.get("user_id"),
            enqueued_at=data.get("enqueued_at"),
            queue_entered_at=data.get("queue_entered_at"),
        )

    def size(self) -> int:
        return self._redis.llen(self._queue_key)
