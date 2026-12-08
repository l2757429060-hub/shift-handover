"""handover -- durable task queues, handover capsules and audit trails for agent teams."""

from .channels import Channel, ChannelRegistry
from .journal import Journal
from .locks import LockTimeout, RepoLock
from .pushguard import AUTH, CONFIG, NETWORK_DOWN, PROTECTED, REJECTED, classify, push, verify
from .queue import Queue
from .scheduler import Scheduler, SchedulerConfig
from .worklog import Worklog

__all__ = [
    "Queue",
    "Journal",
    "Worklog",
    "Scheduler",
    "SchedulerConfig",
    "Channel",
    "ChannelRegistry",
    "RepoLock",
    "LockTimeout",
    "push",
    "verify",
    "classify",
    "AUTH",
    "PROTECTED",
    "REJECTED",
    "NETWORK_DOWN",
    "CONFIG",
]
__version__ = "0.1.0"
