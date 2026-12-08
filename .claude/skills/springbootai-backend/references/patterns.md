# SpringBootAI patterns & annotation catalog

Authoritative, copy-paste-ready patterns. All names here are real exports of
`springbootai.annotations` / `springbootai.orm`. When something is missing, grep the
framework source or read the matching `doc/<MODULE>.md` — do **not** invent API.

Imports come from two main places:
- `from springbootai.annotations import ...` — controllers, services, DI, AOP, security, config.
- `from springbootai.orm import ...` — `Mapper, Select, Insert, Update, Delete, SelectPage, Entity, Index, MapperScan`.

---

## 1. Project skeleton (what `springbootai init` produces)

```
<project>/
├── Application.py                     # @SpringBootApplication entrypoint
├── config/application.yml             # single source of config
├── requirements.txt
└── src/<package>/
    ├── controllers/                   # @RestController classes
    ├── services/                      # @Service classes
    ├── mappers/                       # @Mapper classes (needs __init__.py)
    └── common/                        # response models, exceptions, @ControllerAdvice handlers
```

Entrypoint (`Application.py`):

```python
from springbootai.annotations import SpringBootApplication

@SpringBootApplication(scan_base_packages=["myapp"])   # scans myapp.* for beans
class Application:
    @staticmethod
    def main() -> None:
        from springbootai.main import SpringApplication
        SpringApplication(Application).run()

def create_app():                                      # for: uvicorn Application:create_app --factory
    from springbootai.main import create_app as _create_app
    return _create_app(Application)

if __name__ == "__main__":
    Application.main()
```

Add `@MapperScan(base_packages=["myapp.mappers"])` below `@SpringBootApplication` when using
the ORM. Without it, the framework scans the entrypoint package's `mappers/` dir by default;
explicit is preferred.

---

## 2. Controller

```python
from springbootai.annotations import (
    Autowired, RestController, RequestMapping,
    GetMapping, PostMapping, PutMapping, DeleteMapping,
    RequestParam, RequestBody, PathVariable,
)
from myapp.services.user_service import UserService

@RestController
@RequestMapping("/api/users")          # class-level prefix
class UserController:
    @Autowired
    def __init__(self, user_service: UserService):   # constructor injection by type
        self.user_service = user_service

    @GetMapping("/{user_id}")          # path var {user_id} -> arg user_id
    def get_user(self, user_id: int):
        return self.user_service.get_by_id(user_id)   # returned value is auto-wrapped

    @GetMapping("/")
    def list_users(self, keyword: str = ""):       # plain query param with default
        return self.user_service.search(keyword)

    @PostMapping("/")
    def create_user(self, body: UserCreateDTO):     # Pydantic model param = JSON body
        self.user_service.create(body)
        return "created"
```

Response is wrapped into `{"code":200,"message":"success","data":<returned value>}`.
Return the raw payload; do not build the envelope yourself.

HTTP-verb mappings: `GetMapping, PostMapping, PutMapping, PatchMapping, DeleteMapping`.
Binding: simple query params bind by name with a Python default; a Pydantic-model param binds
as the JSON body. For explicit control use the annotations `RequestParam(name=..., required=,
default=)`, `RequestBody(required=)`, `PathVariable(name=...)`, `RequestHeader`, `CookieValue`
(see `doc/WEB_MODULE.md`).
Other web: `CrossOrigin, ResponseStatus, ControllerAdvice, ExceptionHandler`.

---

## 3. Service

```python
from springbootai.annotations import Autowired, Service, Transactional

@Service
class UserService:
    @Autowired
    def __init__(self, user_mapper: UserMapper):
        self.user_mapper = user_mapper

    def get_by_id(self, user_id: int):
        user = self.user_mapper.find_by_id(user_id)
        if user is None:
            raise ValueError(f"user {user_id} not found")   # -> handled by @ExceptionHandler
        return user

    @Transactional                     # all-or-nothing; rolls back on exception
    def transfer(self, from_id: int, to_id: int, amount: int):
        self.account_mapper.debit(from_id, amount)
        self.account_mapper.credit(to_id, amount)
```

`@Transactional` belongs on Service methods only. Multi-statement writes must be inside one.

---

## 4. Mapper + Entity (PyMyBatis ORM)

```python
# entity
from dataclasses import dataclass
from springbootai.orm import Entity, Index

@Entity("users", indexes=[Index("idx_name", ["name"])], comment="user table")
@dataclass
class User:
    id: int = None        # `id` becomes auto-increment PK
    name: str = ""
    email: str = ""
    age: int = 0
```

```python
# mapper — method bodies stay `pass`/`...`; a runtime proxy replaces them
from typing import Optional
from springbootai.orm import Mapper, Select, Insert, Update, Delete, SelectPage

@Mapper
class UserMapper:
    @Select("SELECT id, name, email, age FROM users WHERE id = #{id}")
    def find_by_id(self, id: int) -> Optional[User]:
        pass

    @Insert("INSERT INTO users(name, email, age) VALUES (#{name}, #{email}, #{age})")
    def insert(self, name: str, email: str, age: int):
        pass

    @Update("UPDATE users SET name = #{name} WHERE id = #{id}")
    def update_name(self, id: int, name: str):
        pass

    @Delete("DELETE FROM users WHERE id = #{id}")
    def delete(self, id: int):
        pass

    @SelectPage("SELECT id, name, age FROM users WHERE age > #{min_age}")
    def page_adults(self, min_age: int, page_num: int, page_size: int) -> list[User]:
        pass   # framework injects LIMIT/OFFSET + runs COUNT automatically
```

- `#{param}` → safe bound value. `#{obj.field}` for nested. Never `${}` with user data.
- Pagination: prefer `@SelectPage`. The method params named **`page_num`** and **`page_size`**
  are auto-extracted as paging (don't put them in the SQL); other params bind as `#{}`.
  Supply an explicit `count_sql=` for complex queries.

---

## 5. AOP / resilience (require Redis for multi-instance correctness)

```python
from springbootai.annotations import (
    Cacheable, CachePut, CacheEvict, Retryable, Recover,
    RateLimit, CircuitBreaker, Idempotent, Lock, Async, Scheduled,
)

@Service
class OrderService:
    @Cacheable(key="order:{order_id}")      # cache read result
    def get_order(self, order_id: int): ...

    @Retryable(max_attempts=3)              # retry on failure
    def call_remote(self): ...

    @RateLimit(max_requests=100, time_window=60, key="user_id")   # needs Redis across workers
    def submit(self, user_id: int): ...

    @Idempotent(key="request_id", expire=300)                     # needs Redis across workers
    def pay(self, request_id: str): ...

    @Scheduled(cron="0 0 2 * * ?", distributed=True, lock_name="daily_settle")  # cluster-once
    def settle(self): ...
```

See `doc/CONCURRENCY_MODULE.md`. In-memory fallbacks are per-process; multi-worker/pod
deployments MUST enable Redis, and `@Scheduled` MUST use `distributed=True` + `lock_name` to
avoid duplicate runs.

---

## 6. Security

```python
from springbootai.annotations import Authenticate, PreAuthorize, Secured, PostAuthorize
from springbootai.security.security_context import SecurityContextHolder

@RestController
@RequestMapping("/api/admin")
class AdminController:
    @Authenticate                                   # must be logged in (valid JWT access token)
    @PreAuthorize("hasRole('ROLE_ADMIN')")          # must have role
    @GetMapping("/stats")
    def stats(self):
        current = SecurityContextHolder.get_context()   # trust identity from here, not the body
        ...

    @Authenticate
    @Secured(["ROLE_FINANCE", "ROLE_ADMIN"])        # any of these roles
    @GetMapping("/ledger")
    def ledger(self): ...
```

Expression helpers: `hasRole('ROLE_X')`, `hasAuthority('perm')`. Prefer `@PreAuthorize` over
`@PostAuthorize` for side-effecting methods.

---

## 7. Beans & configuration

```python
from springbootai.annotations import (
    Component, Configuration, Bean, Value, ConfigurationProperties,
    Primary, Qualifier, Lazy, Scope, PostConstruct, PreDestroy,
    Conditional, ConditionalOnProperty, ConditionalOnMissingBean,
)

@Configuration
class AppConfig:
    @Bean
    def http_client(self) -> SomeClient:        # method name = bean name
        return SomeClient()

# @Value / @ConfigurationProperties are CLASS-level, stacked decorators.
# Keys are dotted config paths (NOT the `${...}` placeholder syntax used in YAML).
@Component
@ConfigurationProperties("app")                 # bind the `app.*` subtree to this bean
@Value("app.name")                              # pull app.name
@Value("app.timeout", default=30)               # pull app.timeout, default 30
class AppSettings:
    pass
```

`@Qualifier("beanName")` disambiguates multiple beans of a type; `@Primary` marks the default
bean; `@Lazy` defers creation; `@Scope` sets singleton/prototype; `@PostConstruct` /
`@PreDestroy` run init/cleanup. See `doc/CONFIG_BINDING_MODULE.md` for how bound values are
exposed on the bean and `doc/BEAN_UTILS.md` for bean helpers.

---

## 8. application.yml essentials

```yaml
server:
  port: ${SERVER_PORT:8000}

database:
  enabled: ${DB_ENABLED:false}       # turn on only when you have a DB
  url: ${DB_URL:}
  username: ${DB_USER:}
  password: ${DB_PASSWORD:}          # from env — never a literal secret

redis:
  enabled: ${REDIS_ENABLED:false}    # required for rate-limit/idempotent/lock/distributed-scheduler across workers

security:
  jwt:
    secret_key: ${JWT_SECRET_KEY:}   # from env
```

Config is read once at startup; restart to apply changes (or use `@RefreshScope` where supported).
See the repo-root `application.yml` for the complete option set.

---

## 9. Other module entrypoints (read the matching doc before use)

| Area | Key annotations / classes | Doc |
|---|---|---|
| Validation | `@Valid`, `@Validated`, `NotBlank`, `Min`, … | `doc/ANNOTATION_MODULES.md` |
| Swagger/OpenAPI | `@Tag`, `@Operation`, `/docs` | `doc/SWAGGER_MODULE.md` |
| Cloud (discovery/feign/gateway/sentinel) | `@EnableDiscoveryClient`, `@FeignClient`, `@EnableGateway`, `@SentinelResource`, `@GlobalTransactional` | `doc/CLOUD_MODULE.md` |
| Messaging | `@RabbitListener`, `RabbitTemplate`, `@KafkaListener`, `KafkaTemplate` | `doc/MESSAGING_MODULE.md` |
| AI | `ChatClient`, `@Prompt`, `@RAG`, `@StructuredOutput`, `@Agent`, `VectorStore` | `doc/AI_MODULE.md` |
| LangChain / LangGraph / MCP | `@LangChainCall`, `@LangGraph`/`@GraphNode`, `@MCPTool`/`MCPClient` | `doc/LANGCHAIN_MODULE.md`, `doc/LANGGRAPH_MODULE.md`, `doc/MCP_MODULE.md` |
| Excel / CSV | `@EnableBatchProcessing`, Excel/CSV helpers | `doc/EXCEL_MODULE.md`, `doc/CSV_MODULE.md` |
| Multi-datasource | `DataSourceContextHolder`, routing annotations | `doc/DATASOURCE_MODULE.md` |
| WebSocket | websocket router | `doc/WEBSOCKET_MODULE.md` |
| Actuator/monitoring | `/actuator/*` (secured) | `doc/ACTUATOR_MODULE.md` |
