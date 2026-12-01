# Signing in to a hospital's FHIR server (SMART Backend Services)

The service reads patient records, and writes warnings back, without a doctor present. To do that it
signs in as itself. The method is SMART Backend Services: our private key signs a short note, and the
hospital's authorization server gives back an access token that lasts a few minutes. See ADR-0017.

## 1. Make a key pair (once per environment)

```
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out som-fhir.pem
```

(For ES384: `openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-384 -out som-fhir.pem`.)

Put `som-fhir.pem` straight into the secret store as `som/<env>/fhir-smart-private-key`, then delete
the local copy. It must never be emailed, committed or pasted into a ticket.

## 2. Give the hospital our public key

```
uv run som-smart jwks --key som-fhir.pem --kid som-2027-01
```

This prints a JWK Set holding the **public** key only. Send it to the hospital's EHR team with the
scopes we need, which are listed in `DEFAULT_SMART_SCOPE` in `services/common/config.py`:

* read: Patient, MedicationRequest, MedicationDispense, MedicationStatement, Observation,
  Condition, AllergyIntolerance, CareTeam;
* create: DetectedIssue, Provenance, AuditEvent.

They register the client and send back a **client id**. Their server may use older SMART v1 scopes
(`system/Patient.read`); if so, set `SOM_FHIR__SMART__SCOPE`.

## 3. Configure

| Setting | Value |
|---|---|
| `SOM_FHIR__SMART__CLIENT_ID` | the client id from the hospital |
| `SOM_FHIR__SMART__KEY_ID` | the `--kid` used above |
| `SOM_FHIR__SMART__PRIVATE_KEY` | from the secret store (or `..._PRIVATE_KEY_FILE` for a mounted file) |
| `SOM_FHIR__SMART__ALGORITHM` | `RS384` (default) or `ES384` |
| `SOM_FHIR__SMART__TOKEN_URL` | only if the FHIR server has no `/.well-known/smart-configuration` |

Leave `SOM_FHIR__BEARER_TOKEN` unset: the service refuses both at once.

## 4. Check it

```
uv run som-smart check
```

Prints `signed in; scope: …; valid for N s`, or the reason it failed. It never prints the token.
In the running service, watch `som_smart_token_total{outcome}`:

* `issued`: normal renewals.
* `failed`: sign-in is failing, so checks show "patient history unavailable". Check the client
  registration, the key id, the clock on the node (assertions are time-limited), and network egress
  to the token endpoint.
* `stale_reused`: renewal failed but the current token was still valid. Investigate before it expires.

## 5. Rotate the key

1. Make a new key with a new `kid` and send the hospital a JWK Set with **both** public keys.
2. Once the hospital confirms, update the secret and `SOM_FHIR__SMART__KEY_ID`, then roll the pods.
3. Ask the hospital to remove the old public key.
