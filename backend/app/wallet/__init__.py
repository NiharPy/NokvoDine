"""The delivery wallet: prepaid courier delivery.

    service.py    the ledger arithmetic, and the only place a balance moves
    razorpay.py   creating an order, and verifying what comes back

⚠️ EVERY BALANCE CHANGE GOES THROUGH `service.py`. Nothing else writes
`delivery_wallets.balance_paise`, because the balance is a cache of the ledger
and the two can only be kept in step by one piece of code that writes both.
`tests/wallet/` asserts they agree, which is what turns that rule from a
convention into a fact.
"""
