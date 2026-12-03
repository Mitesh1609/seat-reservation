# Seat Reservation

A Spring Boot and PostgreSQL service for reserving assigned seats correctly under
contention. The database is the source of truth: concurrent requests use row locks,
deterministic lock ordering, transactions, and unique constraints to prevent
double-selling, per-user limit races, and duplicate idempotent operations.

The detailed design and current limitations are documented in
[WRITEUP.md](WRITEUP.md).

## Current status

Implemented:

- user registration and RS256 JWT authentication;
- administrator-only show and administrator creation;
- atomic, all-or-nothing multi-seat reservation;
- per-user seat limits and idempotent retries;
- owner-only explicit cancellation;
- show state with per-seat status and reconciliation counts;
- liveness, database-backed readiness, Prometheus metrics, and JSON request logs;
- Flyway-managed PostgreSQL schema;
- a non-root, multi-stage Docker image;
- deployment on Render backed by Neon PostgreSQL;
- a safe, one-command concurrency check, verified against the live service.


## Live deployment

The API is deployed at:

```text
https://seat-reservation-ha81.onrender.com
```

The readiness endpoint is:

```text
https://seat-reservation-ha81.onrender.com/actuator/health/readiness
```

On December 3, 2026, the highest verified free-tier burst passed against this
deployment with 1,000 hot-seat requests, concurrency `40`, and 10 users. Exactly one
hot-seat request was confirmed, 999 were declined as already taken, the idempotent
replay passed, the per-user limit allowed four requests and declined two, no network
or `5xx` errors occurred, and the final seat-count reconciliation passed.

A subsequent run at concurrency `50` kept the service available, but 148 requests
returned `5xx` responses. This identifies concurrency `40` as the highest clean
verified result from these free-tier tests; beyond that point, the deployment began
to degrade without becoming completely unavailable.

## Technology

- Java 25
- Spring Boot 4.1
- Spring Data JPA and Spring Security
- PostgreSQL
- Flyway
- Micrometer and Prometheus
- Maven Wrapper

## Correctness model

- Requested seats are locked with `PESSIMISTIC_WRITE` in ascending database ID
  order.
- The user row is locked before checking the user's limit and idempotency key.
- Multi-seat requests are all-or-nothing. If one seat is unavailable, none are
  reserved.
- The same user and idempotency key return the original reservation only when the
  show and seats match; a different request returns `409`.
- Cancellation verifies ownership and the current seat assignment while holding
  locks before making seats available again.
- Money is always represented as integer paise.

## Run locally

### Prerequisites

- JDK 25
- PostgreSQL
- PowerShell 7 for the included local RSA-key script

Create an empty PostgreSQL database:

```sql
CREATE DATABASE seat_reservation;
```

Generate a local JWT signing pair:

```powershell
./scripts/New-LocalJwtKeys.ps1
```

The script writes the keys under the Git-ignored `.local/jwt/` directory and prints
the two resource values required below.

Configure these environment variables in the shell or IntelliJ run configuration:

| Variable | Required | Default or example |
| --- | --- | --- |
| `PORT` | No | `8080` |
| `DB_URL` | No | `jdbc:postgresql://localhost:5432/seat_reservation` |
| `DB_USERNAME` | No | `postgres` |
| `DB_PASSWORD` | Yes | PostgreSQL password |
| `JWT_PRIVATE_KEY` | Yes | `file:///C:/absolute/path/to/private.pem` |
| `JWT_PUBLIC_KEY` | Yes | `file:///C:/absolute/path/to/public.pem` |
| `JWT_ISSUER` | No | `seat-reservation` |
| `JWT_AUDIENCE` | No | `seat-reservation-api` |
| `JWT_ACCESS_TOKEN_TTL` | No | `15m`, maximum `1h` |

Start the service:

```powershell
./mvnw.cmd spring-boot:run
```

Flyway creates the schema on the first startup. Hibernate validates the migrated
schema and never creates or updates it.

### Provision the first administrator

The application intentionally does not store default administrator credentials in
Git or Flyway. For local development, register a user through the public endpoint,
then promote that account using a trusted database session:

```sql
UPDATE users SET role = 'ADMIN' WHERE username = 'admin';
```

Log in again so the newly issued JWT contains the `ADMIN` role. That administrator
can create further administrators through the protected API. In production, this
promotion must be an audited deployment operation using secret-managed credentials.

## API

The local base URL is `http://localhost:8080`.

| Method | Path | Access | Purpose |
| --- | --- | --- | --- |
| `POST` | `/web/v1/user/create` | Public | Register a normal user |
| `POST` | `/web/v1/auth/login` | Public | Obtain a bearer token |
| `POST` | `/web/v1/user/create-admin` | ADMIN | Create another administrator |
| `POST` | `/web/v1/show/create` | ADMIN | Create a show and its seats |
| `GET` | `/web/v1/show/{id}` | Authenticated | Read seats and reconciliation counts |
| `POST` | `/web/v1/shows/{id}/reserve` | Authenticated | Reserve one or more seats |
| `POST` | `/web/v1/reservations/{id}/cancel` | Owner | Cancel a reservation |

Protected requests require:

```text
Authorization: Bearer <access_token>
```

### Register and log in

Register:

```json
{
  "username": "mitesh",
  "password": "example-password-123"
}
```

Send the body to `POST /web/v1/user/create`, then send the same body to
`POST /web/v1/auth/login`. A successful login returns:

```json
{
  "access_token": "<signed JWT>",
  "token_type": "Bearer",
  "expires_in": 900
}
```

Passwords must contain at least 8 characters and at most 72 UTF-8 bytes. Only a
salted BCrypt hash is stored.

### Create a show

Send to `POST /web/v1/show/create` with an administrator token:

```json
{
  "name": "friday-night",
  "seats": ["A1", "A2", "A3"],
  "price_paise": 25000,
  "per_user_limit": 4
}
```

### Reserve seats

Send to `POST /web/v1/shows/{show_id}/reserve`:

```json
{
  "seats": ["A1", "A2"],
  "idempotency_key": "checkout-8bb671ad"
}
```

Success returns `201`. A taken seat, exceeded user limit, or conflicting reuse of
an idempotency key returns `409`. Invalid input returns `400`.

### Cancel a reservation

The reservation owner sends:

```text
POST /web/v1/reservations/{reservation_id}/cancel
```

Cancellation is idempotent: cancelling an already-cancelled reservation returns its
current cancelled state. A user cannot cancel another user's reservation.

API errors contain only the HTTP status and message:

```json
{
  "status": 409,
  "message": "Seats are not available"
}
```

## Health and metrics

| Endpoint | Purpose |
| --- | --- |
| `/actuator/health/liveness` | Internal application liveness |
| `/actuator/health/readiness` | Readiness including PostgreSQL connectivity |
| `/actuator/prometheus` | Prometheus exposition |

Application metrics include:

```text
seat_reservation_reservations_confirmed_total
seat_reservation_reservations_declined_total{reason="seat_taken"}
seat_reservation_reservations_declined_total{reason="per_user_limit"}
seat_reservation_idempotent_replays_total
seat_reservation_seats_available
```

Console logs are JSON. Each response contains an `X-Request-ID`; callers may supply
a safe request ID or allow the service to generate one. Completion logs contain the
request ID, method, path, response status, and duration.

## Database migrations

Migrations live under `src/main/resources/db/migration`. Every migration must be
safe to execute repeatedly. Flyway validates migration names and its destructive
clean operation is disabled.

If an older local database was created by Hibernate before Flyway was introduced,
it has no Flyway history. Reset that disposable local database once, or use a
deliberate baseline procedure if its data must be retained.

## Container image

Build the image:

```powershell
docker build -t seat-reservation .
```

The Dockerfile builds the executable jar in a Java 25 build stage, copies it into a
Java 25 runtime image, and runs with a non-root numeric user. Tests and local secret
files are excluded from the container build context.

At runtime, provide the database variables and mount the RSA key files as read-only
container secrets. Set `JWT_PRIVATE_KEY` and `JWT_PUBLIC_KEY` to their mounted
`file:` locations. The container listens on `PORT`, defaulting to `8080`.

## Build verification

Package the main application without compiling or running test sources:

```powershell
./mvnw.cmd -Dmaven.test.skip=true package
```

The current source packages successfully. The Docker image has not been built on
this workstation because Docker is not installed here.

## Concurrency check

The PowerShell burst script creates a fresh show and temporary users, then verifies
hot-seat contention, an idempotent retry, the per-user limit, zero 5xx responses,
and the final seat-count invariant.

Set the credentials of an existing administrator and run the safe defaults:

```powershell
$env:BURST_ADMIN_USERNAME = 'admin'
$env:BURST_ADMIN_PASSWORD = '<admin-password>'
./scripts/Invoke-LocalBurst.ps1
```

The default run sends 100 hot-seat requests with a concurrency limit of 20. Values
above 500 requests, 50 concurrent requests, or 50 users require the explicit
`-AllowHighLoad` switch. Increase them only against an appropriately sized
environment; the safe local defaults are intended to avoid exhausting a developer
machine.

To run the safe defaults against the live deployment, add:

```powershell
./scripts/Invoke-LocalBurst.ps1 -BaseUrl "https://seat-reservation-ha81.onrender.com"
```
