declare module "*.svg" {
  const content: string;
  export default content;
}

declare module "*.png" {
  const content: string;
  export default content;
}

declare module "*.jpg" {
  const content: string;
  export default content;
}

declare module "@decky/manifest" {
  const manifest: {
    name: string;
    author: string;
    flags: string[];
    api_version: number;
    publish?: {
      tags: string[];
      description: string;
      image: string;
    };
  };
  export default manifest;
}
