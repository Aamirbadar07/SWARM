import "./style.css";
export const metadata = {
  title: "SWARM · Procurement",
  description: "Plan, compare and approve multi-store orders.",
};
export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en-IN">
      <body>{children}</body>
    </html>
  );
}
