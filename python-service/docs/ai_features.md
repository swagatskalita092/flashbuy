# The on-call briefing: a model that chooses, but never writes

`GET /ops/incident-briefing` turns the numbers from `GET /metrics` into a few sentences.

## How it works

1. The program writes one sentence for every value, for example "Stock this server last saw: 15 units."
2. If `ANTHROPIC_API_KEY` is set, a model gets these sentences and answers with the keys of the three most important ones, like `["stock", "queue"]`.
3. The program shows those sentences. Anything else in the answer (free text, unknown keys, too many keys, repeats) is thrown away, and all sentences are shown.

So a reader can only see sentences the program wrote. The answer also holds all values under `facts`, because the model may leave out something important.

Without a key, or when the model is slow or fails, all sentences are shown.

## The first version let false sentences through

Until 25 December 2026 the model wrote free text, and a check compared its digits with the real numbers. An audit found that these passed although they were false:

- "You will be admitted in 41 minutes." The buyer was at **position** 41.
- "Only two people ahead of you, about ten minutes left." Numbers as words were not checked.

A stricter check would only have moved the problem, because free text can be wrong in endless ways. So the free text is gone.

## Tickets do not use a model any more

`GET /waiting-room/explain/{ticket_id}` returns one fixed sentence. A ticket has four possible states, and each has one right sentence, so a model could only add mistakes and cost. This also fixed the answer for expired tickets, which used to be "could not be determined".

## Tests

`tests/test_ai_features.py` sends 17 bad answers through the real path, among them false sentences the old check accepted. None reaches the reader.

## Limits

- **The model can choose badly.** That is why `facts` is always complete.
- **The numbers belong to one replica,** the one that answered, and the sentences say so. For all three together use Grafana.
- **The endpoint has no login,** like `/metrics`.
- **Never tried with a real model.** The tests use stand-ins.
