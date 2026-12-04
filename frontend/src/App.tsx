import { useEffect } from "react";

import ChatApp from "@/components/ChatApp";
import OpsPanel from "@/components/OpsPanel";
import { usePathname } from "@/lib/navigation";

export default function App() {
  const path = usePathname();
  const isOps = path.replace(/\/+$/, "") === "/ops";

  useEffect(() => {
    document.title = isOps ? "Operations · DGMarket AI" : "DGMarket AI";
  }, [isOps]);

  return isOps ? <OpsPanel /> : <ChatApp />;
}
