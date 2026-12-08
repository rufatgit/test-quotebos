export function getAuthorImageUrl(imageUrl, size = 400, authorId = null) {
  if (!imageUrl) return "/placeholder-author.png";

  if (imageUrl.startsWith("/media/authors/")) {
    const url = imageUrl.replace(
      /\/(160|400|800)\//,
      `/${size}/`
    );

    if (authorId === 563) return `${url}?v=2`;
    if (authorId === 104) return `${url}?v=1`;
    if (authorId === 559) return `${url}?v=3`;
    if (authorId === 221) return `${url}?v=1`;
    if (authorId === 531) return `${url}?v=1`;
    return url;
  }

  return imageUrl;
}
