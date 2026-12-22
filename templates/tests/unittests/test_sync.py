import unittest
from unittest.mock import patch, MagicMock
from {{tap_name}}.streams import STREAMS
from {{tap_name}}.sync import write_schema, sync, update_currently_syncing


def fake_stream(name, parent="", children=()):
    """Set parent last: MagicMock takes a "parent" argument of its own."""
    stream = MagicMock(tap_stream_id=name, children=list(children), child_to_sync=[])
    stream.parent = parent
    return stream


def fake_streams(streams):
    """Replace the tap's streams, so these tests hold for any tap."""
    classes = {stream.tap_stream_id: MagicMock(return_value=stream) for stream in streams}
    return patch.dict(STREAMS, classes, clear=True)


def run_sync(streams, selected):
    catalog = MagicMock()
    catalog.get_selected_streams.return_value = [MagicMock(stream=name) for name in selected]
    with fake_streams(streams):
        sync(MagicMock(), {}, catalog, {})


class TestSync(unittest.TestCase):

    def setUp(self):
        patcher = fake_streams([
            fake_stream("child_1", parent="parent"),
            fake_stream("child_2", parent="parent"),
        ])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_write_schema_only_parent_selected(self):
        mock_stream = MagicMock()
        mock_stream.is_selected.return_value = True
        mock_stream.children = ["child_1", "child_2"]
        mock_stream.child_to_sync = []

        client = MagicMock()
        catalog = MagicMock()
        catalog.get_stream.return_value = MagicMock()

        write_schema(mock_stream, client, [], catalog)

        mock_stream.write_schema.assert_called_once()
        self.assertEqual(len(mock_stream.child_to_sync), 0)

    def test_write_schema_parent_child_both_selected(self):
        mock_stream = MagicMock()
        mock_stream.is_selected.return_value = True
        mock_stream.children = ["child_1", "child_2"]
        mock_stream.child_to_sync = []

        client = MagicMock()
        catalog = MagicMock()
        catalog.get_stream.return_value = MagicMock()

        write_schema(mock_stream, client, ["child_1"], catalog)

        mock_stream.write_schema.assert_called_once()
        self.assertEqual(len(mock_stream.child_to_sync), 1)

    def test_write_schema_child_selected(self):
        mock_stream = MagicMock()
        mock_stream.is_selected.return_value = False
        mock_stream.children = ["child_1", "child_2"]
        mock_stream.child_to_sync = []

        client = MagicMock()
        catalog = MagicMock()
        catalog.get_stream.return_value = MagicMock()

        write_schema(mock_stream, client, ["child_1", "child_2"], catalog)

        self.assertEqual(mock_stream.write_schema.call_count, 0)
        self.assertEqual(len(mock_stream.child_to_sync), 2)

    @patch("singer.write_state")
    def test_sync_runs_each_selected_stream(self, mock_write_state):
        first = fake_stream("first")
        second = fake_stream("second")

        run_sync([first, second], selected=["first", "second"])

        first.sync.assert_called_once()
        second.sync.assert_called_once()

    @patch("singer.write_state")
    def test_sync_runs_parent_when_only_child_is_selected(self, mock_write_state):
        parent = fake_stream("parent", children=["child"])
        child = fake_stream("child", parent="parent")

        run_sync([parent, child], selected=["child"])

        parent.sync.assert_called_once()
        child.sync.assert_not_called()
        self.assertEqual(parent.child_to_sync, [child])

    @patch("singer.get_currently_syncing")
    @patch("singer.set_currently_syncing")
    @patch("singer.write_state")
    def test_remove_currently_syncing(self, mock_write_state, mock_set_currently_syncing, mock_get_currently_syncing):
        mock_get_currently_syncing.return_value = "some_stream"
        state = {"currently_syncing": "some_stream"}

        update_currently_syncing(state, None)

        mock_get_currently_syncing.assert_called_once_with(state)
        mock_set_currently_syncing.assert_not_called()
        mock_write_state.assert_called_once_with(state)
        self.assertNotIn("currently_syncing", state) 

    @patch("singer.get_currently_syncing")
    @patch("singer.set_currently_syncing")
    @patch("singer.write_state")
    def test_set_currently_syncing(self, mock_write_state, mock_set_currently_syncing, mock_get_currently_syncing):
        mock_get_currently_syncing.return_value = None
        state = {}

        update_currently_syncing(state, "new_stream")

        mock_get_currently_syncing.assert_not_called()
        mock_set_currently_syncing.assert_called_once_with(state, "new_stream")
        mock_write_state.assert_called_once_with(state)
        self.assertNotIn("currently_syncing", state) 
