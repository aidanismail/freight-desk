import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

function BriefMarkdown({ text }: { text: string }) {
  return <Markdown
    remarkPlugins={[remarkGfm]}
    components={{
      table: ({ children }) => (
        <div className="my-3 overflow-x-auto rounded-lg border border-freight-line">
          <table className="mb-0 [&_th]:bg-freight-canvas [&_tr:nth-child(even)]:bg-freight-canvas/45">{children}</table>
        </div>
      )
    }}
  >{text}</Markdown>;
}

const marketTime = new Intl.DateTimeFormat("id-ID", {
  dateStyle: "medium", timeStyle: "medium", timeZone: "Asia/Jakarta"
});

export default function BriefContent({ brief, latestFearnpulse }: {
  brief: string;
  latestFearnpulse?: string | null;
}) {
  const [body, sources] = brief.replace(/^# Commercial Brief[^\n]*\n+/, "").split("\n### Sumber dan waktu\n", 2);
  const checkedAt = latestFearnpulse ? Date.parse(latestFearnpulse) : NaN;
  return (
    <div className="text-sm [&_h2]:mt-6 [&_h2]:mb-2 [&_h2]:text-base [&_h3]:mt-4 [&_h3]:mb-2 [&_p]:my-1.5 [&_p]:leading-relaxed [&_li]:leading-relaxed [&_p]:wrap-anywhere [&_li]:wrap-anywhere [&_ul]:list-disc [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:pl-5 [&_a]:text-freight-action [&_a]:underline">
      <details>
        <summary>Analisis komersial</summary>
        <BriefMarkdown text={body.replace(/\n## Pembanding pasar\n[\s\S]*?(?=\n## |$)/, "")
          .replace(/\n### (?:Kurva FFA|Freight berdasarkan FFA|Hire Rate berdasarkan FFA)[^\n]*\n[\s\S]*?(?=\n#{2,3} |$)/g, "")} />
      </details>
      {sources && <details>
        <summary>Sumber dan waktu</summary>
        {Number.isFinite(checkedAt) && <p>Fearnpulse dicek ulang {marketTime.format(checkedAt)} WIB.</p>}
        <BriefMarkdown text={sources} />
      </details>}
    </div>
  );
}
