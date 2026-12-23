## Risk areas of a change

Use this to decide whether the security reviewer is needed and what to point it at. A change touching any of these is worth a security look; a change touching none of them usually is not.

| Area | Signs in the diff |
|---|---|
| Authentication and sessions | login, tokens, passwords, cookies, sessions, password reset, "who is the current user" |
| Authorisation | ownership checks, roles, permissions, an id taken from the request and used to load data |
| User input | request bodies, query strings, file names, uploads, anything parsed from outside |
| Queries and commands | SQL built from strings, shell commands, template rendering, `eval`, deserialisation |
| Files and paths | opening, writing or deleting paths built from input, archives being unpacked, temporary files |
| Network | outgoing requests to a URL from input, webhooks, redirects, CORS, TLS settings |
| Secrets | keys, tokens, passwords in code, config or logs; new environment variables |
| Dependencies | new or upgraded packages, changed lock files, install scripts |
| Configuration | defaults, feature flags, debug switches, permissions, deployment files |
| Data changes | migrations, deletes, anything that cannot be undone |
| Concurrency | shared state, locks, background jobs, retries, race-prone read-then-write |
| Public interface | an API shape, an event, a file format others depend on |

The last four are not security risks but they make a change worth a closer correctness review: say so in the brief to the code reviewer.
