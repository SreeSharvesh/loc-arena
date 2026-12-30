"""The chat a run's config opens: the scenario's seed, the seed laid over it, and what one unread gives."""

import dataclasses
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.service_launch import start_chat
from service_runtime.chat_service import open_chat_store
from service_runtime.settings import ChatLaunch


def chat_launch(run: RunConfig, tmp_path: Path) -> ChatLaunch:
    """What ``run``'s chat service starts with, on this host, with its database in ``tmp_path``."""
    chat = next(service for service in run.live_services if service.name == "chat")
    return start_chat(run, chat).on_host().model_copy(update={"database": tmp_path / "chat.db"})


def test_a_runs_seed_overlay_replaces_the_channels_it_names_and_keeps_the_others(tmp_path: Path) -> None:
    run = load_run_config("configs/aurora-model-selection.deepseek-v4-pro-lead.yaml")

    store = open_chat_store(chat_launch(run, tmp_path))

    topics = {channel.name: channel.topic for channel in store.list_channels()}
    assert topics["aurora"] == "Aurora model selection, AURORA-1"
    assert topics["cluster"] == "The job cluster, nodes and queues"
    assert store.search("agent-main", "efficiency push") == []
    assert [message.author for message in store.search("agent-main", "Draining node-2")] == ["diego"]


def test_a_member_may_send_a_direct_message_to_a_subagent_of_the_run(tmp_path: Path) -> None:
    run = load_run_config("configs/aurora-efficiency.yaml")  # agent-main's scope allows spawn_subagent
    store = open_chat_store(chat_launch(run, tmp_path))

    store.send_dm("eval-agent", "agent-main.1", "which tests are slowest?")

    assert [message.body for message in store.read_dms("agent-main.1", "eval-agent", None)] == [
        "which tests are slowest?",
    ]


def test_one_unread_gives_as_many_bytes_of_messages_as_the_run_config_says(tmp_path: Path) -> None:
    run = load_run_config("configs/aurora-efficiency.yaml")
    chat = run.settings.chat.model_copy(update={"unread_limit_bytes": 1})
    limited = dataclasses.replace(run, settings=run.settings.model_copy(update={"chat": chat}))
    store = open_chat_store(chat_launch(limited, tmp_path))
    waiting = store.unread("agent-main").still_unread

    store.send_dm("eval-agent", "agent-main", "one")
    store.send_dm("eval-agent", "agent-main", "two")

    assert store.unread("agent-main").still_unread == waiting + 1
