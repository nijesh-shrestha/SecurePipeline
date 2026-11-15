export const dynamic = 'force-dynamic';

export async function GET() {
  return Response.json(
    {
      socketUrl:
        process.env.NEXT_PUBLIC_SOCKET_URL ?? 'http://localhost:4000',
    },
    {
      headers: {
        'Cache-Control': 'no-store, max-age=0',
      },
    },
  );
}
