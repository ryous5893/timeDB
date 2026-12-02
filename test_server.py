import sqlite3
import unittest

from server import ensure_order_tag_uniqueness


class OrderTagUniquenessTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE order_tags (order_id INTEGER, label TEXT)')
        ensure_order_tag_uniqueness(self.db)

    def tearDown(self):
        self.db.close()

    def test_rejects_duplicate_tag_on_same_order(self):
        self.db.execute('INSERT INTO order_tags VALUES (?,?)', (1, 'priority'))

        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute('INSERT INTO order_tags VALUES (?,?)', (1, 'priority'))

        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM order_tags').fetchone()[0], 1)

    def test_allows_same_tag_on_another_order(self):
        self.db.execute('INSERT INTO order_tags VALUES (?,?)', (1, 'priority'))
        self.db.execute('INSERT INTO order_tags VALUES (?,?)', (2, 'priority'))

        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM order_tags').fetchone()[0], 2)


class ExistingOrderTagTests(unittest.TestCase):
    def test_preserves_existing_duplicates_and_rejects_new_ones(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE order_tags (order_id INTEGER, label TEXT)')
        db.executemany('INSERT INTO order_tags VALUES (?,?)', [(1, 'priority'), (1, 'priority')])
        ensure_order_tag_uniqueness(db)

        with self.assertRaisesRegex(sqlite3.IntegrityError, 'すでに登録されています'):
            db.execute('INSERT INTO order_tags VALUES (?,?)', (1, 'priority'))

        self.assertEqual(db.execute('SELECT * FROM order_tags').fetchall(),
                         [(1, 'priority'), (1, 'priority')])


if __name__ == '__main__':
    unittest.main()
