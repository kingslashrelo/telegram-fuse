from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from telegram_fuse.models import Chunk, Node
from telegram_fuse.store import Store


def test_store_roundtrip(tmp_path: Path):
    store = Store(tmp_path / "metadata.sqlite3")
    node = Node(
        inode=4,
        parent=1,
        name="hello.txt",
        is_dir=False,
        size=6,
        mtime=123.5,
        uid="abc",
        manifest_message_id=10,
        chunks=[Chunk(index=0, message_id=11, size=6, sha256="deadbeef")],
    )
    store.save_node(node)
    loaded = store.load_nodes()
    assert len(loaded) == 1
    assert loaded[0] == node
    store.close()


def test_store_delete_and_next_inode(tmp_path: Path):
    store = Store(tmp_path / "metadata.sqlite3")
    node = Node(
        inode=2,
        parent=1,
        name="a",
        is_dir=True,
        size=0,
        mtime=1.0,
        uid="dir",
    )
    store.save_node(node)
    assert store.next_inode() == 3
    store.delete_node(2)
    assert store.load_nodes() == []
    store.close()


def test_store_can_be_used_from_worker_threads(tmp_path: Path):
    store = Store(tmp_path / "metadata.sqlite3")
    node = Node(
        inode=2,
        parent=1,
        name="worker.txt",
        is_dir=False,
        size=4,
        mtime=1.0,
        uid="worker",
        chunks=[Chunk(index=0, message_id=3, size=4, sha256="abcd")],
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda _: store.save_node(node), range(4)))
        inode = executor.submit(store.next_inode).result()
    assert inode == 3
    assert store.load_nodes() == [node]
    store.close()
