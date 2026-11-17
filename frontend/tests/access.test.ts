import assert from "node:assert/strict";
import { test } from "node:test";

import { canAccess, parseAllowlist, resolveRole, rolesFor, UUID_PATTERN } from "../lib/access.ts";

const staff = parseAllowlist("Chrys@TaskForce.test; second@taskforce.test,  not-an-email ");

test("the allowlist is cleaned and lowercased", () => {
  assert.deepEqual(staff, ["chrys@taskforce.test", "second@taskforce.test"]);
  assert.deepEqual(parseAllowlist(undefined), []);
  assert.deepEqual(parseAllowlist(""), []);
});

test("only a verified email on the list is an employee", () => {
  assert.equal(resolveRole("chrys@taskforce.test", true, staff), "employee");
  assert.equal(resolveRole("CHRYS@taskforce.test", true, staff), "employee");
  assert.equal(resolveRole("customer@example.com", true, staff), "customer");
});

test("nobody gets a role without a verified email", () => {
  assert.equal(resolveRole("chrys@taskforce.test", false, staff), null);
  assert.equal(resolveRole("chrys@taskforce.test", undefined, staff), null);
  assert.equal(resolveRole(null, true, staff), null);
  assert.equal(resolveRole("", true, staff), null);
});

test("an empty allowlist makes nobody an employee", () => {
  assert.equal(resolveRole("chrys@taskforce.test", true, []), "customer");
});

test("employee pages are for employees only", () => {
  for (const path of ["/employee", "/employee/customers", "/employee/customers/abc", "/employee/appointments", "/employee/calls"]) {
    assert.deepEqual(rolesFor(path), ["employee"], path);
    assert.equal(canAccess("employee", path), true, path);
    assert.equal(canAccess("customer", path), false, path);
    assert.equal(canAccess(null, path), false, path);
    assert.equal(canAccess(undefined, path), false, path);
  }
});

test("customer pages need a signed-in user, and public pages need nothing", () => {
  for (const path of ["/customer", "/customer/appointments", "/customer/profile"]) {
    assert.equal(canAccess("customer", path), true, path);
    assert.equal(canAccess(null, path), false, path);
  }
  for (const path of ["/", "/talk", "/login", "/api/livekit/token"]) assert.equal(canAccess(null, path), true, path);
});

test("look-alike paths are not treated as employee pages", () => {
  assert.equal(rolesFor("/employees"), "public");
  assert.equal(rolesFor("/employee-guide"), "public");
});

test("ids are checked before they are used in a backend path", () => {
  assert.ok(UUID_PATTERN.test("3f2b8c1e-0c52-4b7e-9a57-3a1d2f6b9c10"));
  for (const bad of ["", "abc", "../admin/stats", "3f2b8c1e-0c52-4b7e-9a57-3a1d2f6b9c10/../x", "3f2b8c1e0c524b7e9a573a1d2f6b9c10"]) {
    assert.equal(UUID_PATTERN.test(bad), false, bad);
  }
});
