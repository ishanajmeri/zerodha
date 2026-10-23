import { BacktestDetailView } from "@/components/views/BacktestDetail";

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <BacktestDetailView id={id} />;
}
