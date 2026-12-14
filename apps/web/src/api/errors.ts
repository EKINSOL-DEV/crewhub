/* The two answers a save can lose to: a compare-and-swap that lost, and a body the server finds too large. */
import { ApiError } from "./client";

/** A compare-and-swap that lost: someone else saved first. */
export const isConflict = (e: unknown): boolean => e instanceof ApiError && e.status === 409 && e.code === "version_conflict";
export const isTooLarge = (e: unknown): boolean => e instanceof ApiError && e.status === 413;
