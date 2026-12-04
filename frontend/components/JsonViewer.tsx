import { ChevronDown, ChevronRight } from "lucide-react";
import { useState } from "react";

type Json = string | number | boolean | null | Json[] | { [key: string]: Json };

interface Props {
  value: unknown;
  aiPaths?: Set<string>;
  /** paths filled from attachments (shown with a DOC marker) */
  docPaths?: Set<string>;
  /** depth up to which objects/arrays start expanded */
  expandDepth?: number;
  /** bumping this re-mounts the tree (expand/collapse all) */
  version?: number;
}

/** Syntax-highlighted, collapsible JSON with "AI" markers on AI-filled paths. */
const EMPTY = new Set<string>();

export default function JsonViewer({ value, aiPaths = EMPTY, docPaths = EMPTY, expandDepth = 1, version = 0 }: Props) {
  return (
    <div className="font-mono text-[12.5px] leading-[1.6]" key={version} data-testid="json-viewer">
      <Node value={value as Json} path="" depth={0} aiPaths={aiPaths} docPaths={docPaths} expandDepth={expandDepth} last />
    </div>
  );
}

interface NodeProps {
  name?: string;
  value: Json;
  path: string;
  depth: number;
  aiPaths: Set<string>;
  docPaths: Set<string>;
  expandDepth: number;
  last: boolean;
}

function Node({ name, value, path, depth, aiPaths, docPaths, expandDepth, last }: NodeProps) {
  const isArray = Array.isArray(value);
  const isObject = value !== null && typeof value === "object";
  const [open, setOpen] = useState(depth < expandDepth);
  const comma = last ? "" : <span className="j-punc">,</span>;
  const ai = name !== undefined && aiPaths.has(path);
  const doc = name !== undefined && docPaths.has(path);
  const label = name !== undefined && (
    <>
      <span className="j-key">&quot;{name}&quot;</span>
      <span className="j-punc">: </span>
    </>
  );
  const marker = (ai || doc) && (
    <>
      {doc && (
        <span
          title="Taken from an attachment"
          className="ml-1.5 rounded bg-emerald-500/20 px-1 py-px align-middle font-sans text-[10px] font-semibold text-emerald-300"
        >
          DOC
        </span>
      )}
      {ai && (
        <span
          title="Filled by the AI model"
          className="ml-1.5 rounded bg-violet-500/20 px-1 py-px align-middle font-sans text-[10px] font-semibold text-violet-300"
        >
          AI
        </span>
      )}
    </>
  );
  const indent = { paddingLeft: depth ? 16 : 0 };

  if (!isObject) {
    return (
      <div style={indent} className="whitespace-pre-wrap break-all">
        {label}
        <Primitive value={value} />
        {comma}
        {marker}
      </div>
    );
  }

  const entries: [string, Json][] = isArray
    ? (value as Json[]).map((v, i) => [String(i), v])
    : Object.entries(value as Record<string, Json>);
  const [openBr, closeBr] = isArray ? ["[", "]"] : ["{", "}"];

  if (!entries.length) {
    return (
      <div style={indent}>
        {label}
        <span className="j-punc">
          {openBr}
          {closeBr}
        </span>
        {comma}
        {marker}
      </div>
    );
  }

  return (
    <div style={indent}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="-ml-4 inline-flex w-4 items-center justify-center text-faint hover:text-fg"
        aria-label={open ? "Collapse" : "Expand"}
      >
        {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
      </button>
      {label}
      <span className="j-punc">{openBr}</span>
      {marker}
      {!open && (
        <button type="button" onClick={() => setOpen(true)} className="j-punc px-1 hover:text-fg">
          … {entries.length} {isArray ? (entries.length === 1 ? "item" : "items") : "keys"} {closeBr}
          {comma}
        </button>
      )}
      {open && (
        <>
          {entries.map(([key, child], index) => (
            <Node
              key={key}
              name={isArray ? undefined : key}
              value={child}
              path={path ? `${path}.${key}` : key}
              depth={depth + 1}
              aiPaths={aiPaths}
              docPaths={docPaths}
              expandDepth={expandDepth}
              last={index === entries.length - 1}
            />
          ))}
          <div>
            <span className="j-punc">{closeBr}</span>
            {comma}
          </div>
        </>
      )}
    </div>
  );
}

function Primitive({ value }: { value: Json }) {
  if (value === null) return <span className="j-null">null</span>;
  if (typeof value === "string") return <span className="j-str">{JSON.stringify(value)}</span>;
  if (typeof value === "number") return <span className="j-num">{String(value)}</span>;
  return <span className="j-bool">{String(value)}</span>;
}
