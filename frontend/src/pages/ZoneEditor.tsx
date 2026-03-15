import { useParams } from "react-router-dom";

export default function ZoneEditor() {
  const { id, profileId } = useParams<{ id: string; profileId: string }>();
  return <div className="p-6"><h1 className="text-2xl font-bold">Edit Zones — Camera {id}, Profile {profileId}</h1></div>;
}
