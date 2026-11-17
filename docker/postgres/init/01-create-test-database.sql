-- A separate database for automated tests. The tests apply and undo migrations in
-- it, so it must never be the development database.
CREATE DATABASE taskforce_test;
