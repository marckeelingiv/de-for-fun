import os
import sys
from minio import Minio
from minio.error import S3Error


def ensure_bucket(client, bucket_name):
    """S3 data-plane bootstrap; works without provider-specific admin APIs."""
    if not client.bucket_exists(bucket_name):
        client.make_bucket(bucket_name)


def main():
    print("=== Bootstrapping S3 Storage ===")
    
    # Retrieve MinIO settings from env, stripping protocols for the Minio client constructor
    raw_endpoint = os.environ.get("MINIO_ENDPOINT", "localhost:9000")
    endpoint = raw_endpoint.replace("http://", "").replace("https://", "")
    access_key = os.environ.get("MINIO_ACCESS_KEY")
    secret_key = os.environ.get("MINIO_SECRET_KEY")
    if not access_key or not secret_key:
        sys.exit("Set MINIO_ACCESS_KEY and MINIO_SECRET_KEY privately; no default credentials")
    
    print(f"Connecting to S3 at {raw_endpoint}...")
    
    try:
        # Initialize MinIO client
        client = Minio(
            endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=raw_endpoint.startswith("https://")
        )
        
        # Verify and create bucket
        bucket_name = "data-lakehouse"
        ensure_bucket(client, bucket_name)
        print(f"Bucket '{bucket_name}' is available.")
            
        print("=== S3 Bootstrapping Complete ===")
    except S3Error as err:
        print(f"S3 Error: {err}")
        sys.exit(1)
    except Exception as err:
        print(f"Error connecting to S3: {err}")
        sys.exit(1)

if __name__ == "__main__":
    main()
