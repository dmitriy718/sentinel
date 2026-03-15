import { useParams } from "react-router-dom";

export default function ProfileManager() {
  const { id } = useParams<{ id: string }>();
  return <div className="p-6"><h1 className="text-2xl font-bold">Profiles — Camera {id}</h1></div>;
}
