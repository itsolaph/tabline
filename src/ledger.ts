/**
 * Demo-grade JSON ledger. One file, no dependencies.
 * Tracks one tab record per agent address, the settlements credited, and a
 * nullifier banlist. Each seller process owns one file (LEDGER_PATH).
 */
import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import { dirname } from "node:path";
import type { Address } from "viem";
import { LEDGER_PATH, PRICE_PER_CALL_USD } from "./config.js";
import { emptyTab, type TabRecord } from "./policy.js";

interface LedgerFile {
  tabs: Record<string, TabRecord>;
  bannedNullifiers: string[];
  settlements: {
    at: number;
    agent: string;
    amountUsd: number;
    txHash?: string;
  }[];
}

export interface Ledger {
  tabFor(agent: Address): TabRecord;
  recordCharge(agent: Address, usd?: number): void;
  recordSettlement(agent: Address, amountUsd: number, txHash?: string): void;
  banNullifier(nullifier: string): void;
  bannedNullifiers(): ReadonlySet<string>;
  allTabs(): Record<string, TabRecord>;
  /** True if this settlement tx has already been credited to some tab. */
  settlementSeen(txHash: string): boolean;
}

export function createLedger(path: string, defaultPriceUsd = PRICE_PER_CALL_USD): Ledger {
  let cache: LedgerFile | null = null;

  const load = (): LedgerFile => {
    if (cache) return cache;
    cache = existsSync(path)
      ? (JSON.parse(readFileSync(path, "utf8")) as LedgerFile)
      : { tabs: {}, bannedNullifiers: [], settlements: [] };
    return cache;
  };

  const save = () => {
    if (!cache) return;
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, JSON.stringify(cache, null, 2));
  };

  const tabFor = (agent: Address): TabRecord => {
    const l = load();
    const k = agent.toLowerCase();
    if (!l.tabs[k]) l.tabs[k] = emptyTab();
    return l.tabs[k];
  };

  return {
    tabFor,
    recordCharge(agent, usd = defaultPriceUsd) {
      const t = tabFor(agent);
      t.chargedUsd = Math.round((t.chargedUsd + usd) * 1e6) / 1e6;
      t.chargeCount += 1;
      t.lastChargeAt = Date.now();
      save();
    },
    recordSettlement(agent, amountUsd, txHash) {
      const t = tabFor(agent);
      t.settledUsd = Math.round((t.settledUsd + amountUsd) * 1e6) / 1e6;
      load().settlements.push({ at: Date.now(), agent, amountUsd, txHash });
      save();
    },
    banNullifier(nullifier) {
      load().bannedNullifiers.push(nullifier);
      save();
    },
    bannedNullifiers: () => new Set(load().bannedNullifiers),
    allTabs: () => load().tabs,
    settlementSeen(txHash) {
      const h = txHash.toLowerCase();
      return load().settlements.some((x) => x.txHash?.toLowerCase() === h);
    },
  };
}

/** The process-wide ledger at LEDGER_PATH. */
const defaultLedger = createLedger(LEDGER_PATH);
export const {
  tabFor,
  recordCharge,
  recordSettlement,
  banNullifier,
  bannedNullifiers,
  allTabs,
  settlementSeen,
} = defaultLedger;
export { defaultLedger };
