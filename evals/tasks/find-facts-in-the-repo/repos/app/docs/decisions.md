# Decisions

## Prices are whole cents (2 March)

Every price in the code is a whole number of cents. Only `format_cents` turns one into text.

## Volume discount (16 November)

An order whose products cost 100.00 or more together gets 10% off that amount. A smaller order
gets nothing off. Not built yet.
