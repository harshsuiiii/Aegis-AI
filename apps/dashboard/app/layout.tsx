import "@fontsource-variable/inter";
import "./globals.css";
export const metadata = {
  title: "AegisAI · Developer dashboard",
  description: "Inspect synthetic refund evaluations and release evidence.",
};
export default function Root({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
