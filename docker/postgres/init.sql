-- Runs once, when the Postgres volume is first initialised.
-- A separate database for pytest so destructive migration tests never touch dev data.
CREATE DATABASE expense_test;
