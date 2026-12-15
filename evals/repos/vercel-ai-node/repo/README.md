# vercel-ai-node-app

A small command-line program that asks a language model for one sentence and prints it with a usage line.

```sh
npm ci
cp .env.example .env   # fill in the key, then export the variables
npm start
```

Settings come from the environment (see `.env.example`); the SDK also reads its own standard
variables (API key, base URL, region, credentials). Requests are not retried: a failure prints
one line on stderr and the program exits 1.

Dependencies are pinned exactly in `package.json` and `package-lock.json`.

Tests run offline with a fake client: `npm test`.
