---
name: springbootai-backend
description: >-
  Build or modify a backend that uses the SpringBootAI framework (Python
  Spring-style framework on FastAPI: @RestController / @Service / @Mapper /
  @Autowired, PyMyBatis ORM, application.yml). Use this whenever writing
  controllers, services, mappers, entities, config, scheduled tasks, security,
  or wiring beans in a project that imports `springbootai`. It enforces the
  framework's layering, dependency injection, SQL-safety and multi-instance
  production rules so generated code is idiomatic and safe rather than plain
  FastAPI.
---

# Building backends with SpringBootAI

SpringBootAI is a Spring-style **Python** framework running on FastAPI/Starlette/Uvicorn.
You write `@RestController`, `@Service`, `@Mapper`, `@Autowired` and the framework does
component scanning, DI, routing, transactions and lifecycle. It is **not** Java and not a
Spring binding — Java/Maven/JAR concepts do not apply.

Follow the rules below exactly. When a detail is not covered here, read
`references/patterns.md` (full annotation catalog + copy-paste templates) and the
repo's `doc/` module guides (`doc/BEGINNER_GUIDE.md`, `doc/ORM_MODULE.md`,
`doc/WEB_MODULE.md`, `doc/SECURITY.md`, `doc/CONCURRENCY_MODULE.md`) before inventing API.

## 0. Before writing code

1. Confirm the project already uses SpringBootAI (an `Application.py` with
   `@SpringBootApplication`, a `config/application.yml`, imports from
   `springbootai`). If it does, **match its existing package layout and style**.
2. For a brand-new project, scaffold with the CLI instead of hand-making files:
   ```bash
   springbootai init <name> --modules web,orm --database mysql --non-interactive --no-docker
   ```
   Supported `--modules`: `web, orm, ai, cloud, redis`. Databases: `mysql, postgresql, sqlite`.
   This generates `Application.py`, `config/application.yml`, `requirements.txt`, and
   `src/<pkg>/{controllers,services,mappers,common}`. Do not reinvent this structure.
3. Never guess an annotation name. The public API is exported from
   `springbootai.annotations` and `springbootai.orm`; the full catalog is in
   `references/patterns.md`.

## 1. Layering — non-negotiable

Every request flows **Controller → Service → Mapper**. Keep each layer's job pure:

- **`@RestController`** (+ `@RequestMapping("/api/..")` on the class): receives HTTP,
  binds params, calls a Service, returns a value. No business logic, no SQL here.
- **`@Service`**: all business logic. Transactions (`@Transactional`) live here, never on
  controllers or mappers.
- **`@Mapper`**: data access only — SQL on `@Select/@Insert/@Update/@Delete`, method body `pass`.

**MUST**:
- Inject collaborators with `@Autowired` on `__init__` (constructor injection). Type the
  parameters; the container resolves beans by type.
- Let the container own every bean. A class is a bean only if decorated
  (`@RestController/@Service/@Component/@Mapper/@Configuration`) and inside a scanned package.

**MUST NOT**:
- ❌ Never `new` a framework-managed object yourself (`svc = UserService()`,
  `UserMapper()`). A hand-constructed instance is a plain object — `@Transactional`,
  `@Cacheable`, `@RateLimit`, injection, etc. **silently do nothing** on it. Always obtain
  it via `@Autowired`.
- ❌ Never call a Mapper from a Controller directly, or put SQL in a Service/Controller.

## 2. SQL safety — the single most important rule

- **Always bind values with `#{param}`.** It compiles to a real placeholder (`?` / `%s`)
  and passes the value out-of-band — injection-safe. `#{name}` matches the method
  parameter (or `#{user.name}` for nested fields).
- **Never use `${...}` for user input.** `${}` is raw string concatenation. The framework
  blocks it by default and only allows whitelisted *identifiers* (table/column/direction),
  never literals. If you think you need `${}` (e.g. a dynamic sort column), restrict it to a
  server-side allow-list of known identifiers — never interpolate request data.
- Dynamic/conditional SQL: use `@SelectPage` for pagination (auto COUNT + LIMIT/OFFSET) and
  the dynamic-SQL tags (`<if>/<where>/<foreach>`), not Python string building.

## 3. Request/response conventions

- Path variables: a `{name}` segment maps to the handler's `name` argument by name
  (`@GetMapping("/{user_id}")` → `def get(self, user_id: int)`).
- Query/body/header/cookie binding: `RequestParam`, `RequestBody`, `RequestHeader`,
  `CookieValue`, `PathVariable` (see `references/patterns.md`). Pydantic models bind as JSON bodies.
- **Return the payload object directly** (dict / dataclass / list / Pydantic). The framework
  wraps it into the standard envelope `{"code":200,"message":"success","data":...}`. Do not
  hand-build that envelope. Raise exceptions for errors and handle them with
  `@ControllerAdvice` + `@ExceptionHandler` (or the project's `common/handlers.py`).
- Input validation: validate in the Service or with validation annotations
  (`@Valid`/`@Validated`, `NotBlank`, `Min`, …) — never trust raw request data.

## 4. Sync vs async — do not block the event loop

The DB drivers (PyMySQL/DBUtils), `requests`, and most Mapper calls are **synchronous and
blocking**. FastAPI runs plain `def` handlers in a threadpool but runs `async def` handlers on
the event loop.

- **Default to plain `def`** for controllers and services that touch the DB / Mappers /
  blocking clients (this is what the framework's own examples do). The framework offloads them.
- Use `async def` **only** for genuinely async work, and then **never** call a sync Mapper,
  `requests`, or other blocking I/O directly inside it — that stalls every concurrent request.

## 5. Configuration & secrets

- All settings live in `config/application.yml`, read **once at startup** (changing YAML
  requires a restart; it is not hot-reloaded unless you explicitly use `@RefreshScope`).
- Use `${ENV_VAR:default}` placeholders. **Never hard-code secrets** (DB passwords, JWT
  secret, API keys) in YAML or Python — reference env vars: `secret_key: "${JWT_SECRET_KEY:}"`.
- Feature switches gate optional infra: `database.enabled`, `redis.enabled`,
  `rabbitmq.enabled`, `discovery.enabled`, `seata.enabled`, `prometheus.enabled`. Only enable
  what the task needs.

## 6. Security

- Protect endpoints with `@Authenticate` (requires a valid JWT access token), then
  `@PreAuthorize("hasRole('ROLE_ADMIN')")` or `@Secured(["ROLE_A","ROLE_B"])` for authorization.
  Prefer `@PreAuthorize` (pre-execution) over `@PostAuthorize` for anything with side effects.
- Read the caller via `SecurityContextHolder`; never trust a user id taken from the request body.
- The Actuator management endpoints (`/actuator/env`, `/beans`, `/configprops`, `/loggers`,
  `/threaddump`, `/heapdump`) are **secured by default** and require an access-token with an
  admin role. Do not disable that auth, and do not expose management endpoints publicly.

## 7. Production / multi-instance rules (critical)

These guards are **in-memory per process** unless Redis is configured. Under
`uvicorn --workers N`, gunicorn, or multiple pods they break silently:

- `@RateLimit`, `@Idempotent`, `@Lock`, `@CircuitBreaker`: **configure Redis**
  (`redis.enabled: true`) in any multi-worker/multi-replica deployment, otherwise each
  process counts independently (e.g. a rate limit of 100 becomes 100×N).
- `@Scheduled`: the scheduler is per-process — every instance fires the task. For a task that
  must run once cluster-wide, set `@Scheduled(cron="...", distributed=True, lock_name="...")`
  and configure Redis (see `doc/CONCURRENCY_MODULE.md`). Set `lock_ttl` ≥ the task's max runtime.
- The framework is marked Beta. For public/high-concurrency or payment/order/inventory
  core systems, validate the target DB, failure recovery and security baseline first.

## 8. Done-checklist

Before declaring a change complete, verify:
- [ ] New classes are decorated and live inside a scanned package (reachable from
      `scan_base_packages` / `@MapperScan`); Mapper dirs have `__init__.py`.
- [ ] No manual `new` of beans; every dependency comes via `@Autowired`.
- [ ] Every SQL value uses `#{}`; no `${}` carries request data.
- [ ] `@Transactional` is only on Service methods; multi-step writes are inside one.
- [ ] DB/blocking calls are in `def` (not `async def`) handlers.
- [ ] No secrets in code/YAML; env placeholders used.
- [ ] Multi-instance guards (rate-limit/idempotent/lock/scheduled) have Redis / `distributed=True`.
- [ ] Tests added/updated and run (`pytest`), matching the project's existing test style.
