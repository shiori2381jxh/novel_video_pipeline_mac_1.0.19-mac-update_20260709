from app import youtube_schedule_queue as queue


def test_enqueue_appends_later_batch_after_existing_batch(monkeypatch, tmp_path):
    """Removing FIFO sequence ordering would let a newer batch leapfrog work."""
    monkeypatch.setattr(queue, "QUEUE_FILE", tmp_path / "youtube_schedule_queue.json")

    queue.enqueue([{"job_id": "first"}, {"job_id": "second"}])
    queue.enqueue([{"job_id": "third"}, {"job_id": "fourth"}])

    assert [item["job_id"] for item in queue.load_items()] == [
        "first", "second", "third", "fourth",
    ]
    assert [item["state"] for item in queue.load_items()] == ["queued"] * 4


def test_interrupted_submission_without_receipt_leaves_later_queued_work_available(monkeypatch, tmp_path):
    """Do not retry the uncertain item, while allowing later queued work to proceed."""
    monkeypatch.setattr(queue, "QUEUE_FILE", tmp_path / "youtube_schedule_queue.json")

    first, second = queue.enqueue([{"job_id": "first"}, {"job_id": "second"}])
    queue.update_item(first["id"], state="submitting")

    queue.recover_interrupted(lambda _item: False)

    assert [(item["job_id"], item["state"]) for item in queue.load_items()] == [
        ("first", "needs_review"),
        ("second", "queued"),
    ]
    assert queue.next_pending()["id"] == second["id"]


def test_interrupted_submission_with_receipt_allows_next_item(monkeypatch, tmp_path):
    """A saved Studio receipt proves recovery can safely advance the FIFO queue."""
    monkeypatch.setattr(queue, "QUEUE_FILE", tmp_path / "youtube_schedule_queue.json")

    first, second = queue.enqueue([{"job_id": "first"}, {"job_id": "second"}])
    queue.update_item(first["id"], state="submitting")

    queue.recover_interrupted(lambda item: item["job_id"] == "first")

    assert queue.load_items()[0]["state"] == "scheduled"
    assert queue.next_pending()["id"] == second["id"]


def test_recovery_passes_combined_item_to_receipt_check(monkeypatch, tmp_path):
    """A main-and-Short submission must verify both receipts after a restart."""
    monkeypatch.setattr(queue, "QUEUE_FILE", tmp_path / "youtube_schedule_queue.json")

    (item,) = queue.enqueue([{"job_id": "combined", "publish_main": True, "publish_short": True}])
    queue.update_item(item["id"], state="submitting")
    checked_items = []

    queue.recover_interrupted(lambda current: checked_items.append(current) or False)

    assert len(checked_items) == 1
    assert checked_items[0]["job_id"] == "combined"
    assert checked_items[0]["publish_main"] is True
    assert checked_items[0]["publish_short"] is True
