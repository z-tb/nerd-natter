"""The option that makes the push-to-talk key send F13 while Nerd Natter runs."""
import unittest

import helpers

F13 = 0xffca
MENU = 0xff67


class FakeDisplay:
    """Just enough of an X display to see what gets changed."""

    def __init__(self, keysyms):
        self.map = {k: list(v) for k, v in keysyms.items()}
        self.changes = 0

    def get_keyboard_mapping(self, first, count):
        return [list(self.map[first])]

    def change_keyboard_mapping(self, first, rows):
        self.map[first] = list(rows[0])
        self.changes += 1

    def sync(self):
        pass


class KeyRemapTests(unittest.TestCase):
    def setUp(self):
        self.w = helpers.load("nn_watch.py")
        self.d = FakeDisplay({135: [MENU, 0, MENU, 0]})

    def remap(self, name="F13"):
        return self.w.KeyRemap(self.d, {135}, name, fresh=lambda: self.d)

    def test_the_key_sends_f13_while_running(self):
        r = self.remap()
        r.apply()
        self.assertEqual(self.d.map[135][0], F13)
        self.assertEqual(len(self.d.map[135]), 4)          # same shape as before

    def test_the_original_key_comes_back(self):
        r = self.remap()
        r.apply()
        r.restore()
        self.assertEqual(self.d.map[135], [MENU, 0, MENU, 0])

    def test_applying_twice_does_not_loop(self):
        # our own change makes the server send a notice; handling it must not change anything again
        r = self.remap()
        r.apply()
        changes = self.d.changes
        r.apply()
        self.assertEqual(self.d.changes, changes)

    def test_it_comes_back_after_the_map_is_reset(self):
        r = self.remap()
        r.apply()
        self.d.map[135] = [MENU, 0, MENU, 0]               # a layout switch resets the map
        r.apply()
        self.assertEqual(self.d.map[135][0], F13)

    def test_restore_leaves_a_key_someone_else_changed(self):
        r = self.remap()
        r.apply()
        self.d.map[135] = [0xffcb, 0, 0, 0]                # another tool now owns the key
        r.restore()
        self.assertEqual(self.d.map[135][0], 0xffcb)

    def test_an_unknown_name_leaves_the_key_alone(self):
        r = self.remap("banana")
        r.apply()
        self.assertEqual(self.d.map[135], [MENU, 0, MENU, 0])

    def test_other_f_keys_work(self):
        self.remap("f14").apply()
        self.assertEqual(self.d.map[135][0], 0xffcb)

    def test_the_setting_is_off_unless_asked_for(self):
        import os
        self.assertEqual(os.environ.get("NN_REMAP_KEY", ""), "")
        self.assertEqual(self.w.REMAP, "")


if __name__ == "__main__":
    unittest.main()


class KeySetting(unittest.TestCase):
    """The NN_KEYCODES setting: keys, with optional Shift, Control, Alt or Super."""

    @classmethod
    def setUpClass(cls):
        cls.w = helpers.load("nn_watch.py")

    def test_plain_key_is_unchanged(self):
        self.assertEqual(self.w.parse_keys("135"), ({135}, None))

    def test_two_plain_keys_are_held_together(self):
        self.assertEqual(self.w.parse_keys("135,108"), ({135, 108}, None))

    def test_modifiers(self):
        self.assertEqual(self.w.parse_keys("Shift+135"), ({135}, 1))
        self.assertEqual(self.w.parse_keys("ctrl+Shift+135"), ({135}, 5))
        self.assertEqual(self.w.parse_keys("Control+Alt+Super+Menu"), ({135}, 4 | 8 | 64))

    def test_describe_round_trips(self):
        keys, mask = self.w.parse_keys("shift+control+135")
        self.assertEqual(self.w.describe_keys(keys, mask), "Control+Shift+135")

    def test_bad_settings_say_what_is_wrong(self):
        for bad in ("Shift", "wibble+135", "0", "+"):
            with self.assertRaises(ValueError, msg=bad):
                self.w.parse_keys(bad)
